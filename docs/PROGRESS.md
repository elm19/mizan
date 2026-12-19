# Replenishment by Reinforcement Learning: progress

| Part | Content | State |
|---|---|---|
| 1 | Purchasing, costs and supplier lead-time data | **done** (2026-12-19) |
| 2 | Gymnasium environment, DQN and PPO training | **done** (2026-12-19) |
| 3 | Automatic purchase orders, evaluation against Min-Max, documentation | **done** (2026-12-19) |

Goal: an RL agent (DQN / PPO) decides the purchases from the state of the stock, the variability of
the demand and the delays of the vendors, to minimise storage costs + stockout penalties. Its
decisions become purchase orders. Baseline: a static Min-Max (s, S) policy.

`docs/PROPOSAL.md` (the professor's text) **does not exist**. Decision of the student on 2026-12-19: the
request of part 3 (its goal and its tasks) is the reference for the final check, not the professor's own words.

## Part 1 checklist

- [x] 1. Read the existing code, create this file
- [x] 2. Back up `db`, install Purchase
- [x] 3. Costs: company defaults, overridable per product
- [x] 4. Supplier lead times from the real receipts, with a fallback
- [x] 5. Demo data: vendors, Buy route, 2 years of received purchase orders
- [x] 6. One method returning the data of the simulator, documented below
- [x] 7. Views, access rights, tests
- [x] Everything installed in `db`, data method checked on 5 components there

## What was done

In `addons/stock_demand_forecast` (1.3.0, now depends on `purchase_stock`):

| File | Content |
|---|---|
| `models/product_costs.py` | the three costs of a product, storage cost per unit and day |
| `models/res_company.py`, `res_config_settings.py` | the default costs of the company |
| `data/ir_default_data.xml` | initial defaults: 20% a year, 5.00 per missing unit, 20.00 per order |
| `models/product_supplierinfo.py` | observed delays and statistics per vendor and product |
| `models/product_replenishment_data.py` | `_get_replenishment_data`, the data of the simulator |
| `views/product_supplierinfo_views.xml`, `product_views.xml`, `res_config_settings_views.xml` | views |
| `tests/test_purchasing.py` | 16 tests |

In `addons/demand_demo_data` (1.3.0): `purchases.py`, its migration, and 4 tests.

### Where to see it (http://localhost:8069)

- Demand Planning > Purchasing > **Costs**: editable, with a button to go back to the company costs
- Demand Planning > Purchasing > **Supplier Lead Times**: click a line for the list of delays
- Demand Planning > Configuration > Settings > Replenishment Planning: company defaults
- Product variant form > Replenishment tab > Costs; product form > Purchase tab: lead time used
- Purchase > Orders: 155 received orders, vendor reference `DEMAND-PURCHASE-0001` and following

## Decisions

**Costs**
- The company defaults are stored as `ir.default` values of company-dependent fields on the product,
  as Odoo does for its own properties. A product follows the company until a cost is entered on it;
  0 is a real value (free orders). Entering the company value again makes it follow the company again.
- Storage per unit and day = product cost × yearly rate / 365.
- Inventory managers can edit the costs without the right to edit products, as for the rest of the
  planning. Inventory users can only read them.

**Lead times**
- Delay = receipt date − confirmation date (`date_approve`), in calendar days, in the time zone of
  the company. A partially received order counts once per receipt. Returns are ignored. The contacts
  of a vendor count as the vendor.
- From 5 receipts on (`MIN_RECEIPTS`), the real delays are used; before, the delay configured on the
  vendor. The "Based On" column tells which.
- Odoo's own lead time, hence the computed Min/Max, still uses the **configured** delay: the Min-Max
  baseline stays a standard one, and does not know about late vendors.

**Demo data**
- Atlas Steel (promised 7 days, reliable), Bamboo Trading (14, irregular), Global Parts (10, often
  late). 10 components; the Chair Frame is not purchased, since it is manufactured.
- Each receipt is followed by a consumption of the same quantity on the same day (stock move to
  production, origin `DEMAND-PURCHASE-…`), so the stock is unchanged, today as at any past date.
- Odoo 20 only accepts a route on a product when it is "Applicable on Product": the seeding ticks it
  on Buy. The route is only set on products that have a vendor, to avoid the 365 days.
- The vendors changed the lead time of 4 planned components (Steel Leg, Bracket, Screw, Lock): their
  rules are marked **To Compute**, and keep their old Min/Max until Compute is clicked or until their
  next scheduled run.

## The data of the simulator

```python
product._get_replenishment_data(warehouse, history_months=36, horizon_days=90)
```

`product` is one `product.product`. Returns only numbers, strings, `None`, lists and dicts, so it can
be saved with `json.dumps`. Dates are ISO strings, quantities are in the unit of the product, amounts in the
currency of the company. Real values for the Bamboo Panel in `db` on 2026-12-19:

```python
{
  'date': '2026-12-19',                      # today for the company
  'product': {'id': 3, 'code': 'DEMO-COMP-BAMBOO-PANEL', 'name': 'Bamboo Panel', 'uom': 'Units'},
  'warehouse': {'id': 1, 'code': 'WH', 'name': 'My Company'},
  'currency': 'USD',
  'on_hand': 20000.0,                        # physical stock, reservations not deducted
  'incoming': [],                            # confirmed and not received, earliest first:
      # {'date': '2026-12-26',               #   expected date; in the past = late
      #  'quantity': 300.0, 'ordered_on': '2026-12-19' or None, 'reference': 'P00156', 'vendor_id': 26 or None}
  'demand': {
    'start': '2023-12-20',                   # date of quantities[0], None without any sales
    'quantities': [...1095 floats...],       # one per day until yesterday, 0 included
    'sources': [{'product_id': 8, 'code': 'DEMO-GARDEN-TABLE', 'quantity_per_unit': 6.0}, ...],
  },
  'forecast': {
    'method': 'average',                     # 'model': trained model; 'average': mean of the last 365 days
    'model': None,                           # name of the model
    'start': '2026-12-19',                   # date of quantities[0]: today
    'quantities': [39.15, ...],              # horizon_days floats
    'daily_deviation': 33.57,                # standard deviation of the daily demand around it
  },
  'vendor': {'id': 27, 'name': 'Bamboo Trading', 'price': 2.7, 'min_quantity': 50.0},   # or None
  'lead_time': {                             # None without a vendor
    'source': 'observed',                    # or 'configured'
    'mean_days': 15.12, 'deviation_days': 7.31,          # to use; deviation is 0 when 'configured'
    'configured_days': 14,
    'receipt_count': 52,
    'observed_mean_days': 15.12, 'observed_deviation_days': 7.31,
    'observed_days': [10, 14, 13, ...],      # every receipt, oldest first, even when there are too few
    'observed_on': ['2024-01-22', ...],      # added by part 2: the date of each of these receipts
  },
  'costs': {
    'unit_cost': 2.7, 'holding_rate': 0.2,
    'holding_per_unit_day': 0.001479, 'stockout_per_unit': 5.0, 'per_order': 20.0,
  },
}
```

The vendor is the one chosen on the reordering rule, or else the one Odoo would pick. With several
prices, it is the one for the smallest quantity.

## Tests

Not on `db`: on a temporary copy. From Git Bash, at the root of the project:

```bash
export MSYS_NO_PATHCONV=1
docker exec odoo20-db pg_dump -U odoo -Fc db > backups/copy.dump
docker exec odoo20-db createdb -U odoo -T template0 test_rl
docker exec -i odoo20-db pg_restore -U odoo -d test_rl --no-owner < backups/copy.dump
docker exec odoo20 /entrypoint.sh odoo -d test_rl --no-http -p 8070 --max-cron-threads=0 \
    --stop-after-init --test-tags /stock_demand_forecast,/demand_demo_data
docker exec odoo20-db dropdb -U odoo --force test_rl
```

Add `-u stock_demand_forecast,demand_demo_data` when a field or a view changed. One class:
`--test-tags /stock_demand_forecast:TestCosts`. Splitting the suite into several processes on the same
database does not make it faster: Odoo locks the same rows whenever a test creates a company.

Last result (2026-12-19): 82 tests (62 from before, 20 new), 0 failure. Odoo may announce 84: the same filter also
runs 2 tests of its own web client. Count about 3 minutes.

To apply the code to `db`: the same command with `-d db -u stock_demand_forecast,demand_demo_data` and without
`--test-tags`, then `docker restart odoo20`. Back up first. To restore part 0:
`backups/db_2026-12-19_before_part1_upgrade.dump`.

## What part 2 needs to know

- **Python libraries** (solved by part 2: see `Dockerfile`): the `odoo:20.0` image (Python 3.12) has no numpy, hence no Gymnasium nor
  PyTorch. What is installed by hand in the container is lost when it is recreated: use an image built from
  a Dockerfile, or train outside of Odoo on the JSON above.
- **Costs to review before training**: the stockout penalty is the same 5.00 for every product, so
  for a screw that costs 0.045 it is about 110 times the product. Storage is cheap next to it: the agent will
  keep large stocks unless the costs are set per product.
- **Initial stock**: 4 components have 20,000 units (Bracket, Leg, Panel, Screw), that is 2 months to 2
  years of demand. Start the episodes from random stocks, not only from the current one.
- **Last days of demand**: the demo sales stop on 2026-12-17. The following days are zeros in
  `quantities`, more and more of them as time goes by: cut them before training.
- **Demand of the components** is placed on the day the finished product is sold, not on the day it is built.
- **Trained models**: a component without a rule on Demand Forecast gets the average. Choose that method
  on it and click Train to get a model. Today: Screw, Chair Frame, Lock.
- **Delays**: the products of one vendor are received together in the demo, so they have the same delays.
  There is no real order to receive at the moment: `incoming` was checked with the tests and with a
  cancelled transaction.
- Draft requests for quotation are not in `incoming`. Part 3 must take them into account not to order twice. *(Done by part 3.)*

---

# Part 2

## Part 2 checklist

- [x] 1. Read the existing code, check that part 1 works in `db`, add this checklist
- [x] 2. Image with numpy, gymnasium, CPU torch and stable-baselines3; `compose.yml`; clear error without them
- [x] 3. Simulator: `gymnasium.Env` without Odoo, `check_env`, seed, costs checked by hand
- [x] 4. No leak: the last 6 months cut before anything is computed (demand, receipts, scaling, forecasts)
- [x] 5. DQN and PPO: one product first, then 10 components of 3 vendors, settings chosen on a validation period
- [x] 6. Odoo model of the trained agents, training in the background, progress, errors
- [x] 7. Views and tests
- [x] Agents trained from Odoo in `db`, reloaded after a restart, deciding on the real current state

## What was done

| File | Content |
|---|---|
| `Dockerfile`, `requirements.txt`, `.dockerignore`, `compose.yml` | image `odoo20-rl:20.0`: `odoo:20.0` + pinned libraries, CPU only |
| `addons/stock_demand_forecast/tools/replenishment_dataset.py` | what the agents learn from; the only place where the held-out months are cut |
| `.../rl/environment.py` | the simulator, `ReplenishmentEnv` (no Odoo import) |
| `.../rl/policies.py` | Min-Max, agent, `evaluate`, search of the best Min-Max, check of the blind spots |
| `.../rl/training.py` | DQN and PPO with Stable-Baselines3 |
| `.../rl/worker.py` | the process Odoo starts to train or to decide |
| `.../models/replenishment_agent.py` | model `replenishment.agent` |
| `.../views/replenishment_agent_views.xml`, `data/replenishment_agent_cron.xml`, `static/src/replenishment_agent.*` | screens, scheduled action, live progress |
| `.../tests/test_replenishment_env.py`, `test_replenishment_agent.py` | tests |

Where to see it: **Demand Planning > Purchasing > Replenishment Agents**
(http://localhost:8069/odoo/replenishment-agents). Create an agent, click **Train**, then **Decide Now**.

## Results

Daily cost (USD: storage + stockout + orders) on the validation period, 2025-12-18 to 2026-06-17.
Real demand, 100 runs that only differ by the vendor delays, same delays for every policy. Lowest in bold.

| Component | Vendor delay (mean, max) | PPO | DQN | Tuned Min-Max | Usual Min-Max | Tabular Q-learning |
|---|---|---|---|---|---|---|
| Bamboo Panel | 14, 35 | **2.68** | 3.05 | 3.69 | 11.28 | 8.50 |
| Seat Cushion | 14, 35 | **1.58** | 1.69 | 2.26 | 4.60 | 4.37 |
| Cabinet Lock | 16, 30 | **0.41** | 0.50 | 0.53 | 0.92 | 0.98 |
| Steel Leg | 7, 9 | **1.14** | 1.41 | 1.29 | 2.62 | 2.62 |
| Steel Tube | 7, 9 | **1.71** | 1.94 | 2.04 | 3.03 | 3.95 |
| Steel Sheet | 7, 9 | 2.46 | 2.34 | 2.49 | 2.50 | **2.29** |
| Steel Bracket | 7, 9 | 1.43 | 1.45 | 1.41 | 1.32 | **1.31** |
| LED Module | 16, 30 | 1.30 | 1.43 | **1.19** | 6.60 | 8.78 |
| Lamp Shade | 14, 35 | 1.16 | 1.16 | **0.97** | 4.30 | 6.68 |
| Assembly Screw | 16, 30 | 0.85 | 0.93 | **0.78** | 276.13 | 211.84 |

- **PPO** beats every Min-Max on 5 components out of 10, and loses to the best of them on the 5 others. **DQN** beats
  them all on 3, is level with the best on 1 (Tube), and loses to it on 6. On the **Bracket**, both are worse than
  even the usual Min-Max.
- Against the *usual* Min-Max only, PPO is cheaper on 8, level on 1 (Sheet) and worse on 1 (Bracket). That is not the
  achievement it seems: this formula only knows the delay promised by the vendor. Most of the gap
  disappears once the Min-Max is tuned with the real delays.
- The agents win mostly where the demand has a trend or a season: they adapt, a fixed Min and Max
  cannot. On stable demand a well-tuned Min-Max is as good or better, and much simpler.
- The Screw figures of the usual Min-Max come from the penalty of 5.00 per missing unit, for a screw that costs 0.045.
- "Tuned" is searched in the same simulator and on the same training period as the agents. The usual and tabular
  Min-Max are those of `tools/`, with the same data. Neither the costs nor the baselines were
  changed after seeing results.

### A defect of some agents: the blind spots

Asked for an order with an **empty stock and nothing on order**, the PPO agent of the **Lock** orders nothing when the demand is
very low (2 a day today, 5.8 on average in training), and that of the **Screw** orders nothing on 99% of the training
days (0% on the validation days). The reason: an agent that plays well is almost never out of stock, so it
learns nothing about it. The average costs above do not show it.

Tried: 25% of the training episodes starting empty, and 25% with a demand 0.25 to 2 times the real one. It repaired the
Lock and the Screw's training days, but the Screw kept its blind spot at low demand, the Steel Tube gained one it did not have, and the
Screw PPO went from 0.85 to 1.88 a day. **Not kept.**

Instead, each decision comes with `reliable`: False when the agent would order nothing today even with an empty
stock. The quantity is not changed. The form shows a warning.

### Decisions on the real stock of 2026-12-19

| Component | In stock | PPO | DQN |
|---|---|---|---|
| LED Module | 0 | 718 | 1149 |
| Steel Sheet | 80 (3 days) | 1360 | 680 |
| Steel Tube | 150 (3 days) | 716 | 955 |
| Cabinet Lock | 40 (19 days) | 0, **unreliable** | 701 |
| the 6 others | 60 days or more | 0 | 0 |

No purchase order was created (155 before and after).

### Limits of these results

- The validation period is **one** sequence of demand: the runs only vary the delays, so "better" covers the luck of the
  delays, not that of the demand.
- The settings were chosen on this period, with the LED Module, Panel and Bracket (2 seeds each). It was not used to choose the
  version of the agent kept within a training. Still, the final judgement is the held-out period, in part 3.
- One seed per agent in `db`. Another seed moved the cost by 2 to 9% for DQN and PPO, and by 19% for the DQN of the Bracket.
- The Min-Max orders any quantity; the agents choose among 8. That favours the Min-Max a little.
- Deciding on the real stock necessarily reads the latest demand, hence the held-out months. No training, setting or
  comparison used them. The Lock's blind spot was first seen that way, then studied on the training and validation data only.

## Decisions

**Simulator** (`rl/environment.py`)
- A day: decide, receive, serve the demand, pay the costs on what is left.
- **Lost sales**, not backorders: the cost in Odoo is paid once per missing unit. With backorders, once it is paid,
  delivering late would cost nothing more, and nothing would push the agent to do it.
- Cost = storage per unit and day × stock + penalty × missing units + cost per order. Reward = −cost × constant. The purchase price is left
  out: every policy buys what is consumed.
- **Actions** (8): nothing, or 0.25, 0.5, 0.75, 1, 1.25, 1.5 or 2 times the economic order quantity, in whole units and never below the vendor's
  minimum.
- **State** (18 numbers, relative to the average demand of the training): stock, late orders, expected orders in 5 groups
  of dates, stock + orders, days covered, demand over 7 and 28 days, its variability, forecast, mean and deviation of the
  delays, day of the week, season.
- **Random demand**: the real demand of the same weekday, up to 4 weeks before or after. **Random delays**: drawn from
  the real receipts, 12 of them per episode, so an order may be late or overtake another one.
- Episodes of 180 days from a random stock. Comparisons start from a sufficient stock, for no policy to pay for the start.

**No leak** (`build_dataset`)
- Held out: from **2026-06-18**, the 6 months before the last sale. Training from 2024-01-16 to 2025-12-17, validation
  the next 182 days (a day or so apart for some products).
- Demand and receipts are cut there first; scaling, quantities, baselines and forecasts are computed afterwards. The scaling,
  the quantities and the baselines only use the training period. A test replaces the held-out months by
  absurd values, and checks that the dataset does not change.
- The forecast of part 1 is **not** used: its models learnt from the whole history. Each day uses the
  demand before it only: 28-day average, then a regression (trend, season, weekday) after 18 months of history.

**Training** (`rl/training.py`)
- PPO 200,000 days, DQN 120,000, networks of 2 × 64. All the settings are in `DEFAULT_SETTINGS`.
- What made them learn: rewards scaled so that all the products have similar ones (the most useful), and a first exploration that orders
  from time to time instead of nearly every day.
- The version kept is the best one in the simulator, not on the validation period: choosing there kept
  lucky versions (a Bracket agent at 1.35 in validation cost 10.15 in the simulator).

**In Odoo** (`replenishment.agent`)
- A training is a separate process with low priority, started by a scheduled action. Not a thread: Odoo
  restarts the server when a job lasts more than 120 s. It writes files; Odoo reads them in short transactions. In `db`, with 3 trainings
  running: no transaction older than 2 s, about 340 MB each, 27 to 76 s per agent.
- 3 trainings at a time: system parameter `stock_demand_forecast.agent_processes`.
- The model file only contains weights, read with `weights_only=True`: a file cannot run code.
- Without the libraries: the form says which are missing, Train and Decide give an error, the rest of the app works.
- One Odoo container per data folder: a second one would not see the processes of the first.

## Commands

From Git Bash, at the root of the project (`export MSYS_NO_PATHCONV=1`).

```bash
docker compose up -d --build            # build the image and start

# Before an upgrade: back up, and check that the file can be read
docker exec odoo20-db pg_dump -U odoo -Fc db > backups/db_$(date +%F).dump
docker exec -i odoo20-db pg_restore -l < backups/db_$(date +%F).dump | grep -c "TABLE DATA"
docker exec odoo20 /entrypoint.sh odoo -d db --no-http -p 8071 --max-cron-threads=0 \
    --stop-after-init -u stock_demand_forecast
docker restart odoo20
```

Training from the command line, as the button does (`docker exec -i odoo20 /entrypoint.sh odoo shell -d db --no-http`):

```python
agent = env['replenishment.agent'].create({'product_id': product.id, 'algorithm': 'ppo', 'seed': 0})
agent.action_train(); env.cr.commit()   # the server does the rest
```

Tests: same commands as in part 1, on a temporary copy. While a copy exists, http://localhost:8069 asks which
database to use, and the server also runs the scheduled actions of the copy. Add
`-u stock_demand_forecast` after a change of view or field.

Last result (2026-12-19): **109 tests, 0 failure** (both addons, plus 2 of the Odoo web client), in two runs:
the 24 of the agents and the simulator (18 s, with trainings of 300 days), then the 85 others (about 3 minutes).

Backups of part 2: `backups/db_2026-12-19_before_part2.dump` is the database without any agent. To go back to it, also
restore the previous code.

## What part 3 needs to know

- **The API**: `agents._decide()` returns `{agent: {'quantity': 718.0, 'state': {...}, 'reliable': True}}`. It orders nothing.
  Several agents at once take a few seconds in all; call it once for all of them.
- **Always test `reliable`.** When it is False, do not follow the quantity: use
  `agent.results['tuned']['levels']` (`[min, max]`) or the other algorithm. Keep a limit on the quantities as well.
- *(Solved by part 3: they are now in `incoming`, with `confirmed: False`.)* **Draft requests for quotation are not in the state** (`incoming` only has confirmed orders): take them into account, or
  the agents will order again every day until the RFQ is confirmed.
- **Evaluation on the held-out months**: from `agent.holdout_start` to the last sale (2026-12-17; what follows is only zeros).
  `evaluate` only knows 'training' and 'validation': add a period whose demand and delays come from the new months, with the
  same rule for the forecasts (only the past of each day). Keep the scaling, the quantities and the weights of the
  agent, which are in `agent.dataset` and `agent.model_file`.
- **Do not train again before this evaluation**, nor choose anything after looking at it: one shot.
- Levels of the baselines: `agent.results[name]['levels']`, with name `tuned`, `formula` or `q_learning`. Show the tuned one,
  not only the usual formula, or the agents look better than they are.
- Report by component, with PPO and DQN, the share of demand served, and several seeds if time allows.
- The demo data launches the Dual Monitor Arm in the last 10 weeks (read in its code, not in the data): the demand of the Steel Tube, Bracket and
  Screw will change level in the held-out months. No policy has learnt it.
- 4 components have 20,000 units in stock: nothing to order for months. LED, Steel Sheet, Steel Tube and Lock are the ones to demonstrate.

---

# Part 3

## Part 3 checklist

- [x] 1. Check parts 1 and 2 in `db` (20 agents reload and decide; no mail can leave), back up, add this checklist
- [x] 2. Decisions: RL replenishment method with the choice of the agent, daily job, stored decisions
- [x] 3. Purchase orders: RFQ by the standard mechanism, optional confirmation with a limit, no duplicate, isolated errors
- [x] 4. Evaluation on the held-out months, run **once**, with the protocol below
- [x] 5. Comparison in Odoo: table and charts, per product and overall
- [x] 6. Tests of the full path
- [x] 7. `docs/RAPPORT.md` (French) and `README.md`
- [x] Full path demonstrated in `db` on localhost:8069
- [x] Final check, requirement by requirement

## Evaluation protocol

Written on 2026-12-19 **before** computing anything on the held-out months, so that nothing can be chosen after seeing them.
The code is first run on the validation period, to find its bugs there.

- **Period**: from the `holdout_start` of the agents (2026-06-18) to the last sale. Real demand, in its real order.
- **Frozen**: weights, scaling, order quantities and costs of the agents of part 2. The forecast of a day only uses the days before it.
- **Delays**: 300 simulations per policy. Each order takes a delay drawn from the receipts of the held-out months.
  Simulation n meets the same delays whatever the policy.
- **Stressed scenario**: the same delays, twice as far from their average, and one order in ten takes one average delay more.
  No policy is trained nor tuned again for it.
- **Static policies**: (s, Q) and (s, S) tuned by the same search, in the same simulator, on the same training period as the agents.
- **Tabular Q-learning**: the levels of the existing method, learnt on the last year of the training period.
- **Usual Min-Max**: the formula of Odoo's planning, as a reference: it is what a company has before any tuning.
- **Seeds**: 5 trainings per algorithm (DQN, PPO, Q-learning). Seed 0 of DQN and PPO is the agent in `db`; the 4 others are
  trained with the same settings and data. All of them count, none is selected.
- **Tuning**: the same 120 random episodes of 180 days for (s, Q) and (s, S), a grid then 3 finer searches.
- **Uncertainty**: 95% interval of the gap to (s, S), from the delays and from the trainings together.
- **Verdict of a product**: the average of the 5 seeds against the tuned (s, S), and how many seeds are cheaper.

## What was done

In `addons/stock_demand_forecast` (1.5.0):

| File | Content |
|---|---|
| `models/replenishment_decision.py` | model `replenishment.decision`, daily job, RFQ, automatic confirmation |
| `models/stock_orderpoint.py`, `product_planning.py` | method Reinforcement Learning, choice of the agent, standard scheduler kept away |
| `models/product_replenishment_data.py` | RFQs not confirmed yet are part of the state |
| `models/res_company.py`, `res_config_settings.py` | automatic confirmation (off) and its maximum amount |
| `rl/evaluation.py`, `rl/policies.py` | the comparison, (s, Q), the tuning of the static policies |
| `tools/replenishment_dataset.py` | `add_holdout`, `stress_delays` |
| `models/replenishment_evaluation.py` | model `replenishment.evaluation`, `get_comparison_data` |
| `models/replenishment_job.py` | what trainings and evaluations share: queue, process, progress, errors |
| `static/src/replenishment_comparison.*` | screen Agents vs Min-Max |
| `tests/test_replenishment_orders.py`, `test_replenishment_evaluation.py` | tests |
| `README.md`, `docs/RAPPORT.md` | documents |

## Decisions

- **One decision per product, warehouse and day**, guaranteed by a constraint of the database, not only by the code. A failed decision
  is tried again by the next run of the day; the others are kept.
- **The order goes through `stock.rule.run`**, as a reordering rule does: vendor, price, dates, one RFQ per vendor. An RFQ with a
  buyer is left alone, as Odoo does.
- **The standard scheduler** skips the product/warehouse pairs of the agents in `_procure_orderpoint_confirm`, the method
  that both the scheduler and the deliveries use. A person may still order by hand.
- **Unreliable agent**: the Min-Max tuned in part 2 decides, and the decision says so.
- **Confirmation**: after all the products of the day, on the total of the order with taxes. It never confirms an order that
  contains something the agents did not order, nor above the approval amount of the managers.
- **Cost chart**: a policy above 5 times the Min-Max is written under the chart instead of drawn, or the others cannot be read.

## Results

Evaluation run once, on 2026-12-19, from Odoo, on the 10 components: about 15 minutes. All the figures are in `docs/RAPPORT.md` and on the
screen Agents vs Min-Max. Total cost per day:

| | (s, Q) | (s, S) | Usual Min-Max | Q-learning | DQN | PPO |
|---|---|---|---|---|---|---|
| Real delays | 31.93 | 34.56 | 652.09 | 560.11 | 19.89 | 19.44 |
| ... without the Steel Tube | 17.52 | 17.90 | 632.80 | 542.63 | 17.49 | 17.57 |
| ... nor the Seat Cushion | 13.54 | 13.81 | 623.90 | 533.78 | 15.66 | 15.79 |
| More irregular delays | 97.55 | 85.48 | 622.46 | 563.64 | 25.64 | 54.05 |

Nothing was trained, tuned or changed in the evaluation after seeing them. What was computed afterwards only describes
them: demand per month, missing units per month, totals without a product.

## Demonstration in `db`

1. Checked: no mail server, vendor addresses in `example.invalid`. Backup `backups/db_2026-12-19_before_orders.dump`.
2. LED Module, Steel Tube, Steel Sheet and Cabinet Lock given to their PPO agents, then the scheduled action run: P00157 (Global Parts) and
   P00158 (Atlas Steel) created.
3. Run again: nothing more.
4. Automatic confirmation on, limit 4,000, run again: P00157 (3,726.00) confirmed, P00158 (8,186.85) left to a person. Then switched off.
5. Standard scheduler with a minimum of 500,000 on these rules and on one control product, in a cancelled transaction: only the control was ordered.

No mail was created. 155 orders before, 157 after.

**The scheduled action is active**: every day at 3:00, if the server is on, these four products may get new RFQs.

## Tests of part 3

Last result (2026-12-19): **141 tests, 0 failure** (both addons, plus 2 of the Odoo web client; Odoo may announce 143), in one run of 3 to 4 minutes, on a copy of `db` with the final code. See `README.md`. The
installation from scratch was also tested, in an empty database. Its trainings were not run again.

## Final check

There is no `docs/PROPOSAL.md`. The requirements below are those of the **request of part 3**, as the student decided: they are not the
professor's own words. Compare them with the original subject before handing in.

| Requirement | State | Proof |
|---|---|---|
| The agents decide each day from the live Odoo state | done | `_cron_order_from_agents`, scheduled action at 3:00; screen Decisions of the Agents |
| RL method for purchased products, with the choice of the agent | done | screen Products; `test_choice_from_the_product` |
| Same code as the training to read the state | done | `ReplenishmentEnv.observe`, used by `rl/worker.py` for the decisions |
| Decision stored: state, quantity, agent, date, order | done | `replenishment.decision`; `test_request_for_quotation` |
| RFQ with the right vendor, price, quantity and date, by the standard mechanism | done | `_order_quantity`; `test_request_for_quotation`, `test_minimum_and_unit_of_the_vendor`; P00157, P00158 |
| Automatic confirmation, off by default, with a maximum amount | done | Settings; `test_confirmation`, `test_above_the_limit`, `test_settings` |
| Running twice does not order twice | done | constraint `_one_per_day`; `test_twice_the_same_day`; shown in `db` |
| The Min/Max scheduler does not order these products | done | `test_scheduler_of_odoo`; shown in `db` |
| A missing vendor, agent or an error does not block the others | done | `test_errors_do_not_block_the_others`, `test_deleted_agent`, `test_order_that_cannot_be_confirmed` |
| Evaluation on the 6 held-out months, same demand, delays and costs | done | `rl/evaluation.py`; `tests/test_replenishment_evaluation.py` |
| (s, Q), (s, S), tabular Q-learning, DQN and PPO | done | screen Agents vs Min-Max |
| Static policies tuned on the training period | done | `tune_static` |
| Several seeds and many delay scenarios | done | 5 seeds, 300 simulations |
| Cost in three parts, service level, stock, orders, spread | done | table The figures; `docs/RAPPORT.md`, section 6 |
| Stressed scenario | done | button More Irregular Delays |
| Table and charts in Odoo, per product and overall | done | Analysis > Agents vs Min-Max |
| Tests of the full path, with duplicates, limit and errors | done | `TestReplenishmentOrders`, `TestReplenishmentFullPath` |
| Report in French, README with installation, tests and demo | done | `docs/RAPPORT.md`, `README.md` |
| Real numbers, also where the Min-Max wins, with the reasons | done | `docs/RAPPORT.md`, sections 6.2, 6.3 and 7 |
| Check against the professor's own text | **missing** | the text is not in the project |
| A Min-Max recalculated over time, as a fairer opponent | done later | see "Results of the additional comparison" below |

---

# Connection

Goal: one application that answers one question, "How much should I order, and what will it cost me?". Manual, Sales History,
Demand Forecast and Reinforcement Learning become four ways to answer it, with the same demand, vendor delays and costs.

    Demand -> Suppliers & Costs -> Decision (one of the 4 methods) -> Orders -> Results

## Connection checklist

**Stage 1 - Same costs and delays for Min/Max**
- [x] 1.1 Option "Use costs and real delays", per product, company default, off
- [x] 1.2 Service level from the costs, safety stock from the demand and the delays
- [x] 1.3 Explanation in plain words, with what changed
- [x] 1.4 Switched on for 3 purchased components in `db`
- [x] Tests on a copy, `db` upgraded

**Stage 2 - A cost for every method**
- [x] 2.1 Estimated cost per day of the current method and of the others, in three parts
- [x] 2.2 Same demand, delays and costs, in the existing simulator, in the background process
- [x] 2.3 Manufacturing delay and launch cost; "not available" for a short shelf life
- [x] 2.4 Labelled as an estimate
- [x] Tests on a copy, `db` upgraded

**Stage 3 - One flow**
- [x] 3.1 Overview, first screen of the app
- [x] 3.2 Menus in the order of the flow, no screen lost
- [x] 3.3 Same blocks in the same order on the product, whatever the method
- [x] 3.4 "RL: ..." models renamed, with a migration
- [x] 3.5 Same words everywhere
- [x] Tests on a copy, `db` upgraded, screens looked at

**Stage 4 - Both halves in the same comparison**
- [x] 4.1 Protocol written before running
- [x] 4.2 Sales History and Demand Forecast recalculated every month, original and with costs; tuned Min-Max tuned every month
- [x] 4.3 Code tested on the validation period
- [x] 4.4 Run once on the 6 test months
- [x] 4.5 Shown apart from the original results, with one recommendation per product
- [x] Tests on a copy, `db` upgraded

**Stage 5 - Documents**
- [x] 5.1 `docs/RAPPORT.md`
- [x] 5.2 `README.md`
- [x] Temporary database deleted

## Protocol of the additional comparison (stage 4)

Written on 2026-12-19, before any of the code below was run, on the validation period or on the test months. Nothing in this
section is changed after the results; they are added in a section of their own.

**What was already known when these rules were written.** This is not a blind test:
- the 6 test months (2026-06-18 to 2026-12-17) were already played in the first evaluation, and its results were read;
- the estimates of stage 2 play the last 180 days, nearly the same months, with today's Min and Max. They were read too, and
  show what to expect of the costs and real delays.

This is why it is an *additional* comparison, shown apart. The first evaluation stays the only blind one.

**Question.** What would the methods of the app have cost over the same 6 months, if they had been recalculated every month as the
app does, and how do they compare with the agents?

**What is the same as in the first evaluation.** The 10 purchased components, the simulator, the real demand, the two scenarios
(real delays, more irregular delays), the costs, the stock on the first day, the 300 simulations and their random numbers, the
reference (Min-Max tuned once, before the 6 months) and the way gaps and 95% intervals are calculated.

**What is added: 5 policies, all of the form "at or below Min, order up to Max".**

| Policy | Min and Max calculated by |
| --- | --- |
| Sales History | the code of the app, option off |
| Sales History + Costs and Real Delays | the code of the app, option on |
| Demand Forecast | the code of the app, option off, model "Linear Regression" (the default one), trained again at each date |
| Demand Forecast + Costs and Real Delays | the same, option on |
| Tuned Min-Max, Every Month | the tuning of the first evaluation (same search, 120 simulations), on the last 365 days before the date |

**Dates.** Calculated on 2026-06-18, then on the 1st of July, August, September, October, November and December. The new levels
apply from that day on, until the next date.

**What each calculation may use.** Only the sales and the receipts of the days before its date. The calculation runs the real code of
the app with "today" set to the date, in a transaction that is always rolled back: no forecast, rule or training of the database
changes. With fewer than 5 receipts before the date, the promised delay is used, as in the app.

**Settings.** Those of the rule of the product, as for the line "Usual Min-Max" of the first evaluation, and the defaults of the company
without a rule: every month, service level of 95%, 12 months of sales. The Assembly Screw is therefore replenished every day, because its
rule says so. No setting is searched for.

**Agents.** Not run again: their lines, and all the others, are those of the first evaluation.

**Checks, or the result is refused.**
1. The reference, simulated again, gives the stored cost of the first evaluation.
2. The costs of the product are those of the first evaluation.
3. The stored results of the first evaluation are the same before and after (checksum).

**Recommendation for a product.** Made from the real delays scenario.
1. Candidates, from the simplest to the most complex: Sales History, Sales History + Costs and Real Delays, Demand Forecast, Demand
   Forecast + Costs and Real Delays, Reinforcement Learning (DQN and PPO, with the average of their 5 trainings). The two tuned
   Min-Max are only yardsticks: the app has no method that tunes them.
2. The cheapest candidate is found. Another one is *clearly* more expensive when the difference is greater than both
   sqrt(a² + b²), a and b being the 95% half-intervals of the two gaps to the reference, and 5% of the cheapest cost.
3. The simplest candidate that is not clearly more expensive than the cheapest is recommended. Between DQN and PPO, the cheaper one.
4. It is written with its reason in one sentence. The method of a product is never changed automatically.

**Order of the work.** The code is tested on the validation period (2025-12-18 to 2026-06-17, recalculated on 2025-12-18 and on the
1st of each following month), only to find errors. Then it is run once on the 6 test months.

### Test of the code on the validation period (2026-12-19, before the 6 test months)

Run on the temporary copy, on 2025-12-18 to 2026-06-17, with the 10 components, 300 simulations and 120 for the tuning: 4 minutes a
component. Looked at to find errors only:
- one error was found and corrected, by the tests rather than by this run: training a forecast empties the memory where the calculated
  rule lives, so the rule is now created again after each training;
- the database has the same forecasts and rules before and after the 70 calculations (10 components, 7 dates);
- the 5 policies get levels of the expected size at each date, and the reference with the levels of the first evaluation is played;
- no setting, rule or threshold of the protocol was changed. The only change after this run is a label ("Reinforcement Learning (PPO)"
  instead of "PPO" in the recommendation).

These figures are not results: the agents' settings were chosen on this period.

## Results of the additional comparison (stage 4)

Run **once** on 2026-12-19 in `db`, from the button *Compare* of Results > Agents vs Min-Max: evaluations 11 to 20, 3 to 4 minutes each,
9 at a time. Nothing was changed after the results.

**Checks of the protocol.** (1) The reference, simulated again, gives the stored cost for the 10 components in both scenarios. (2) Same costs. (3) The 120
lines of the first evaluation and the 20 agents are identical, column by column, to the backup made before stage 1.

Cost per day, total of the 10 components:

| Policy | Real delays | Gap to the reference | More irregular delays | Real delays, without the Screw |
|---|---|---|---|---|
| Sales History | 598.65 | +564.09 ± 5.12 | 567.28 | 42.14 |
| Sales History + Costs and Real Delays | 31.39 | -3.17 ± 0.57 | 43.14 | 18.22 |
| Demand Forecast | 577.51 | +542.95 ± 5.32 | 569.05 | 56.28 |
| Demand Forecast + Costs and Real Delays | 28.00 | -6.56 ± 0.46 | 41.65 | 15.89 |
| DQN (first evaluation) | 19.89 | -14.67 ± 2.07 | 25.64 | 18.85 |
| PPO (first evaluation) | 19.44 | -15.12 ± 2.56 | 54.05 | 16.79 |
| Min-Max tuned once (reference) | 34.56 | | 85.48 | 33.76 |
| Min-Max tuned every month | 26.01 | -8.55 ± 0.71 | 107.35 | 25.18 |

**What it says**
- The costs and the real delays are the largest gain, far before the agents.
- The agents stay the cheapest in total, because of one product: the rule of the Assembly Screw is replenished every day, which makes
  109 to 119 orders of 20 in 183 days, against 3 or 4 with the agents. Without it, the
  forecast with the costs is slightly cheaper than PPO.
- The advantage of the agents on the Steel Tube in the first evaluation (1.88 against 16.66) came from a Min-Max that was never recalculated: 1.82 with Sales History
  + Costs and Real Delays.
- With more irregular delays, DQN is the cheapest, with or without the Screw.

**Recommended**: Sales History for the Bracket; Sales History + Costs for the Cushion, the Lamp Shade, the LED Module and the Tube; Demand Forecast for the Sheet; Demand
Forecast + Costs for the Panel and the Leg; PPO for the Lock; DQN for the Screw. No method was changed in `db`.

**Not done, on purpose**: a longer cycle for the Screw. It would probably reduce the gap to the agents, but choosing it now would be tuning on the test months.

## What to know about the code of this section

| File | Content |
|---|---|
| `tools/stock_levels.py` | the two formulas: service level from the costs, safety stock from the demand and the delays |
| `models/stock_orderpoint.py` | the option, its explanation, `_get_virtual`: a rule in memory, to know what another method would calculate |
| `models/replenishment_estimate.py` | estimated cost of every method, today's settings |
| `models/planning_flow.py`, `views/planning_flow_templates.xml` | the five blocks of a product |
| `models/demand_overview.py`, `static/src/demand_overview.*` | the Overview |
| `models/replenishment_monthly.py`, `rl/comparison.py` | the additional comparison and the recommendation |
| `migrations/1.8.0/post-rename.py` | the new names of the forecasting models, only where the old default name was kept |
| `tests/test_connection.py`, `tests/test_monthly_comparison.py` | the tests |

- `planning_today` in the context replaces the date of the day in the sales, the receipts and the forecasts. Only the additional comparison uses it.
- The menus moved: in the older sections of this file, *Purchasing > Costs* and *Supplier Lead Times* are now in **Suppliers & Costs**, *Purchasing > Replenishment Agents* and *Decisions*
  in **Decisions**, *Analysis* is **Results**.
- Estimates (stage 2) play the last 180 days with levels calculated from these same days. They are not a comparison, and the screen says so.
- The option does not use the cost of an order: how often to order stays a setting.
