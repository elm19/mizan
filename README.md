# Demand Planning for Odoo 20

One question: **how much should I order, and what will it cost me?** The application always answers it in the same order:

**Demand → Suppliers & Costs → Decision → Orders → Results**

The decision can be made by four methods, from the simplest to the smartest. They share the same demand, vendor delays and costs.

| Method | How it decides | What it adds to the one before |
|---|---|---|
| Manual | You enter the Min and the Max | – |
| Sales History | Min and Max calculated from the average of the past sales | follows the sales |
| Demand Forecast | Min and Max calculated from the sales predicted by a model | sees the trend and the seasons |
| Reinforcement Learning | an agent (DQN or PPO) trained in a simulator chooses a quantity each day | looks at the stock and the orders of the day, with no fixed level |

Sales History and Demand Forecast have an option, **Use Costs and Real Delays**. It gives them what the agents already use: the costs of
the product, and the delays measured on the real receipts instead of the promise of the vendor.

- [docs/RAPPORT.md](docs/RAPPORT.md): the report, in French (method, results, limits)
- [docs/PROGRESS.md](docs/PROGRESS.md): technical notes, decisions and evaluation protocols

| Folder | Content |
|---|---|
| `addons/stock_demand_forecast` | the application: forecasts, Min/Max, simulator, agents, orders, comparison |
| `addons/demand_demo_data` | 3 years of sales and 2 years of receipts, generated |
| `Dockerfile`, `compose.yml` | Odoo 20 with PyTorch (processor only), and PostgreSQL 17 |

## Installation from scratch

You need Docker with Compose, about 8 GB of memory for it, and the port 8069 free. The commands below are for Git Bash on
Windows, or any Linux or macOS terminal.

```bash
export MSYS_NO_PATHCONV=1                      # only useful in Git Bash
echo "DB_PASSWORD=choose-a-password" > .env    # only if there is no .env yet

docker compose up -d --build                   # the first build downloads PyTorch

# Create the database "db" with the application and its sample data: about 3 minutes
docker exec odoo20 /entrypoint.sh odoo -d db --no-http -p 8071 --max-cron-threads=0 \
    --stop-after-init -i demand_demo_data,stock_demand_forecast
docker restart odoo20
```

Open http://localhost:8069. In a new database, the login is `admin` and the password `admin`: change it.

A new database has no trained agent. To get them:

1. **Demand Planning > Decisions > Agents > New**: choose a component (code `DEMO-COMP-…`) and an algorithm, then click **Train**.
   One agent takes about 1 to 2 minutes, in the background.
2. To compare, train DQN **and** PPO for the same component. Select them in the list and click **Evaluate**. Each component is trained again
   with 4 other seeds and simulated 300 times: about 15 minutes with 10 at once on 12 cores. By default, 3 run at a time.

## The menus

| Menu | Content |
|---|---|
| **Overview** | the five steps, what each method uses, what needs attention today |
| **Demand** | forecasts against sales, trained models, training runs |
| **Suppliers & Costs** | real delay of each vendor; storage, stockout and order costs |
| **Decisions** | the method of each product, the decisions of the agents, the agents |
| **Orders** | what is below its Min, requests for quotation, purchase and manufacturing orders |
| **Results** | estimated cost of each method, Agents vs Min-Max, all the figures |
| **Configuration** | defaults of the company, forecasting models |

The **Replenishment** tab of a product follows the same order: expected demand, vendor delay and costs, decision and why, order, cost.

## Daily use

- **Choose the method**: Decisions > Products and Methods, or the Replenishment tab of the product. Then click **Train** or **Compute**.
- **Use the costs and the real delays**: an option of the product, for Sales History and Demand Forecast. Off by default; the default of the
  company is in Configuration > Settings.
- **Compare the costs**: **Estimate the Costs** plays every available method in the simulator, in the background. It is an estimate of today's settings. The
  fair comparison, on months that followed the calculations, is in Results > Agents vs Min-Max.
- **Recommended method**: in the second tab of that screen and on the product. The application never changes a method by itself.
- **Orders of the agents**: a scheduled action decides every day at 3:00. **Decide and Order** does the same at once. A product is ordered at most
  once a day, and the Min/Max scheduler of Odoo leaves these products alone.
- **Automatic confirmation**: Configuration > Settings. Off by default; above the maximum amount, a person must confirm.
- **Stop the agents**: give the product another method. To stop them all, archive the scheduled action *Demand Planning: daily decisions and orders of the
  agents* (Settings > Technical > Scheduled Actions, in developer mode).

## Demo in 5 minutes

For the database `db`, with its trained agents, its two comparisons, and the orders P00157 and P00158. It follows the five steps.

| Time | Where to click | What to show |
|---|---|---|
| 0:00 | **Overview** | One question, five steps, four methods from the simplest to the smartest. The table shows what each one uses. |
| 0:40 | **Demand > Forecast vs Sales** | Step 1: the sales, and what the model predicts. A component inherits the demand of the products that contain it. |
| 1:10 | **Suppliers & Costs > Vendor Delays** | Step 2: Global Parts promises 10 days and takes about 16. The original formula believed the promise. |
| 1:35 | **Decisions > Products and Methods**, open *Steel Stand Leg*, tab **Replenishment** | Step 3, a calculated method: the five blocks, the Min and the Max, what the costs and the real delays changed. |
| 2:10 | Open *Cabinet Lock*, same tab | The same five blocks with an agent: what it saw, what was decided, and the safety net that replaced it that day. |
| 2:45 | **Orders > Purchase Orders**, P00157 then P00158 | Step 4: one was confirmed automatically; the other was above the limit of 4,000 and waits for a person. |
| 3:10 | **Results > Agents vs Min-Max** | Step 5, first evaluation: 6 months that no policy had seen. The agents cost 42% to 44% less than a Min-Max tuned once. |
| 3:40 | Tab **Every Method, Recalculated Monthly** | The honest follow-up: with the costs and the real delays, the simple methods close most of the gap. The notice says why it is not a blind test. |
| 4:15 | Click *Steel Tube* in the last table | Recalculated every month, Sales History with the costs does as well as PPO: 1.82 against 1.88 a day. |
| 4:35 | **All Products**, table **Recommended method** | A simple method for 8 components, an agent for 2, each with its reason. Nothing changes automatically. |

Do not click **Train** or **Evaluate** on an agent during the demo: a new training replaces the agent that was evaluated. **Decide and Order** creates real
requests for quotation.

## Tests

They run on a temporary copy, never on `db`:

```bash
export MSYS_NO_PATHCONV=1
docker exec odoo20-db createdb -U odoo -T template0 test_rl
docker exec odoo20-db sh -c 'pg_dump -U odoo -Fc db | pg_restore -U odoo -d test_rl --no-owner'
docker exec odoo20-db psql -U odoo -d test_rl -c "update ir_cron set active = false"

docker exec odoo20 /entrypoint.sh odoo -d test_rl --no-http -p 8075 --max-cron-threads=0 \
    --stop-after-init --test-tags /stock_demand_forecast,/demand_demo_data

docker exec odoo20-db dropdb -U odoo --force test_rl
```

The last lines must say `0 failed, 0 error(s)`: 185 tests. It takes about 6 minutes. Do not restart `odoo20` meanwhile: the tests run
inside it and would stop halfway. While `test_rl` exists, http://localhost:8069 asks which database to use.

Add `-u stock_demand_forecast` after changing a field or a view. Only the path from the decision to the received order:
`--test-tags /stock_demand_forecast:TestReplenishmentOrders,/stock_demand_forecast:TestReplenishmentFullPath`.

## Back up and upgrade

```bash
docker exec odoo20-db pg_dump -U odoo -Fc db > backups/db_$(date +%F).dump
docker exec -i odoo20-db pg_restore -l < backups/db_$(date +%F).dump | grep -c "TABLE DATA"   # must not be 0

docker exec odoo20 /entrypoint.sh odoo -d db --no-http -p 8071 --max-cron-threads=0 \
    --stop-after-init -u stock_demand_forecast
docker restart odoo20
```

Never run `docker compose down -v`: it deletes the database.
