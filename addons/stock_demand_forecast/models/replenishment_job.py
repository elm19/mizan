import json
import logging
import os
import shutil
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path

import psutil

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import config

from ..tools.replenishment_dataset import NotEnoughData

_logger = logging.getLogger(__name__)

ADDON_PATH = Path(__file__).resolve().parents[1]
JOB_MODELS = ['replenishment.agent', 'replenishment.evaluation', 'replenishment.estimate.run']
BUSY = ('queued', 'running')
# Each one takes a core and about 400 MB of memory.
DEFAULT_PROCESSES = 3


class ReplenishmentJob(models.AbstractModel):
    """Work that takes minutes, done by a process of its own (`rl/worker.py`).

    The process knows neither Odoo nor the database: everything goes through files, in a directory
    next to the filestore. The scheduled action starts the processes and collects their results, in
    short transactions. The models have a `state`, with at least `queued`, `running` and `failed`.
    """
    _name = 'replenishment.job'
    _description = 'Background Work of the Replenishment Agents'

    progress = fields.Float(readonly=True, copy=False, aggregator=False)
    error = fields.Text(readonly=True, copy=False)
    started_on = fields.Datetime(readonly=True, copy=False)
    duration = fields.Float('Duration (s)', digits=(16, 0), readonly=True, copy=False, aggregator=False)
    job_token = fields.Char(readonly=True, copy=False, groups='base.group_system')
    job_pid = fields.Integer(readonly=True, copy=False, groups='base.group_system')

    @api.ondelete(at_uninstall=True)
    def _unlink_stop(self):
        self.sudo()._clean_up()

    # === To define === #

    def _prepare_job(self):
        """Return the command of `rl/worker.py`, its `job.json`, and the content of other files by name."""
        raise NotImplementedError

    def _save_progress(self, progress):
        self.write({'progress': progress['progress'] * 100})

    def _save_result(self, directory, result):
        raise NotImplementedError

    # === Schedule === #

    @api.model
    def _trigger_runner(self, at=None):
        self.env.ref('stock_demand_forecast.ir_cron_replenishment_agents').sudo()._trigger(at)

    @api.model
    def _run_jobs(self):
        """Collect the work that is over, then start what waits. Each record is saved on its own,
        and nothing is locked while the processes work."""
        all_jobs = [self.env[name].with_context(active_test=False) for name in JOB_MODELS]
        for jobs in all_jobs:
            for job in jobs.search([('state', '=', 'running')]):
                try:
                    with self.env.cr.savepoint():
                        job._collect()
                except Exception as error:
                    _logger.exception("The result of %s could not be read", job)
                    job._fail(_("The result could not be read: %s", error))
                self.env['ir.cron']._commit_progress(1)
                if job.state != 'running':
                    # Once the result is safe in the database.
                    job._clean_up()
                    self.env['ir.cron']._commit_progress()
        limit = self.env['ir.config_parameter'].sudo().get_int('stock_demand_forecast.agent_processes')
        free = (limit or DEFAULT_PROCESSES) - sum(jobs.search_count([('state', '=', 'running')]) for jobs in all_jobs)
        for jobs in all_jobs:
            for job in jobs.search([('state', '=', 'queued')], order='write_date, id'):
                if free <= 0:
                    break
                free -= job._start()
                self.env['ir.cron']._commit_progress(1)
        if any(jobs.search_count([('state', 'in', BUSY)], limit=1) for jobs in all_jobs):
            # The forms do not wait for the next minute: see `_read_progress`.
            self._trigger_runner(fields.Datetime.now() + timedelta(minutes=1))

    def _start(self):
        """Prepare the data and start the process. Return whether it started."""
        self.ensure_one()
        try:
            self.env['replenishment.agent']._check_libraries()
            with self.env.cr.savepoint():
                command, job, files = self._prepare_job()
        except (UserError, NotEnoughData) as error:
            self._fail(str(error))
            return False
        except Exception as error:
            _logger.exception("The data of %s could not be prepared", self)
            self._fail(_("The data could not be prepared: %s", error))
            return False
        self.job_token = uuid.uuid4().hex
        directory = self._get_directory()
        try:
            directory.mkdir(parents=True)
            (directory / 'job.json').write_text(json.dumps(job), encoding='utf-8')
            for name, content in files.items():
                (directory / name).write_bytes(content)
            with open(directory / 'log.txt', 'wb') as log:
                process = subprocess.Popen(
                    self._get_command(command, directory), cwd=ADDON_PATH, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as error:
            self._fail(_("The process could not start: %s", error))
            return False
        self.write({
            'state': 'running',
            'progress': 0,
            'job_pid': process.pid,
            'started_on': fields.Datetime.now(),
        })
        return True

    def _collect(self):
        """Save what the process wrote: its progress, its results or its failure."""
        self.ensure_one()
        directory = self._get_directory()
        alive = self._is_alive()  # before reading: it may end in between
        result = self._read_json(directory / 'result.json')
        if result is None and alive:
            if progress := self._read_json(directory / 'progress.json'):
                self._save_progress(progress)
            return
        if result is None:
            self._fail(_(
                "The work was interrupted: the server restarted, or ran out of memory. "
                "Start it again.") + self._get_log_end(directory))
            return
        if 'error' in result:
            self._fail(result['error'] + self._get_log_end(directory))
            return
        self._save_result(directory, result)

    def _fail(self, message):
        self.ensure_one()
        _logger.warning("%s failed: %s", self, message)
        self._clean_up()
        self.write({'state': 'failed', 'progress': 0, 'error': message})

    def _read_progress(self):
        """What the process wrote last, to display it without waiting for the next minute."""
        self.ensure_one()
        directory = self._get_directory()
        if (directory / 'result.json').exists() or not self._is_alive():
            self._trigger_runner()
        return self._read_json(directory / 'progress.json') or {}

    # === Process === #

    def _get_directory(self):
        self.ensure_one()
        return Path(
            config['data_dir'], 'replenishment_agents', self.env.cr.dbname, f'{self.id}_{self.job_token}')

    @api.model
    def _get_command(self, command, directory):
        return [sys.executable, '-m', 'rl.worker', command, str(directory)]

    def _get_process(self):
        """The running process of the record. The number alone is not enough: after a restart of
        the server, it may be that of something else."""
        self.ensure_one()
        if not self.job_pid or not self.job_token:
            return None
        try:
            process = psutil.Process(self.job_pid)
            return process if any(self.job_token in part for part in process.cmdline()) else None
        except psutil.Error:
            return None

    def _is_alive(self):
        return self._get_process() is not None

    def _clean_up(self):
        """Stop the process if it still runs, and forget it with its files."""
        for job in self.filtered('job_token'):
            if process := job._get_process():
                try:
                    process.kill()
                    process.wait(5)
                except psutil.Error:
                    pass
            if job.job_pid:
                try:
                    os.waitpid(job.job_pid, os.WNOHANG)  # leaves no defunct process behind
                except (AttributeError, OSError):
                    pass  # started before the last restart, or collected already
            shutil.rmtree(job._get_directory(), ignore_errors=True)
            job.write({'job_token': False, 'job_pid': 0})

    @api.model
    def _read_json(self, path):
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None

    @api.model
    def _get_log_end(self, directory):
        try:
            lines = (directory / 'log.txt').read_text(encoding='utf-8', errors='replace').strip().splitlines()
        except OSError:
            return ''
        return '\n\n' + '\n'.join(lines[-15:]) if lines else ''
