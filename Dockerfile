# The official Odoo image, with what it takes to train the replenishment agents on the processor.
FROM odoo:20.0

USER root
COPY requirements.txt /tmp/requirements.txt
# The packages go to /usr/local, and those of the distribution are left in place. The list is
# complete: without --no-deps, pip would also replace jinja2, which Odoo uses.
RUN pip install --no-cache-dir --break-system-packages --no-deps --ignore-installed \
        -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    && python3 -c "import gymnasium, numpy, stable_baselines3, torch"
USER odoo
