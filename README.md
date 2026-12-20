# Mizan Buyer for Odoo 20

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

1. **Replenishment > Products**: give a component (code `DEMO-COMP-…`) the method *Reinforcement Learning*, then click **Train an Agent**.
   One agent takes about 1 to 2 minutes, in the background, and is given to the product when it is ready.
2. To compare, train DQN **and** PPO for the same component. Select them in the list and click **Evaluate**. Each component is trained again
   with 4 other seeds and simulated 300 times: about 15 minutes with 10 at once on 12 cores. By default, 3 run at a time.

## The menus

| Menu | Content |
|---|---|
| **Forecast** | one product at a time: sales, predictions, accuracy, quantity to order |
| **Replenishment** | the method and the quantities of each product; the decisions of the agents |
| **Reporting** | estimated cost of each method; Agents vs Min-Max |
| **Configuration** | defaults of the company, forecasting models, trained models, agents, vendor delays, costs |

The orders are where Odoo puts them: Inventory > Replenishment, Purchase and Manufacturing. The **Replenishment** tab of a product shows the
method, its result, why, and what it costs.

## Daily use

- **Choose the method**: Replenishment > Products, or the Replenishment tab of the product. Then click **Update**: it trains and
  computes only what is missing or out of date.
- **Choose the forecasting model**: **Compare Models** shows the accuracy of the models already trained. Use one of them as it is, train another type,
  or **Train All and Use the Best**.
- **Create an agent**: **Train an Agent** on the product. By default it trains PPO and DQN and keeps the cheapest. The product must have a vendor.
- **Use the costs and the real delays**: an option of the product, for Sales History and Demand Forecast. Off by default; the default of the
  company is in Configuration > Settings.
- **Compare the costs**: **Estimate the Costs** plays every available method in the simulator, in the background. It is an estimate of today's settings. The
  fair comparison, on months that followed the calculations, is in Reporting > Agents vs Min-Max.
- **Recommended method**: in the second tab of that screen and on the product. The application never changes a method by itself.
- **Orders of the agents**: a scheduled action decides every day at 3:00. **Decide Now** does the same at once. An agent decides at most
  once a day, and the Min/Max scheduler of Odoo leaves these products alone.
- **Manual or automatic orders**: the field **Orders** of each product. *Manual* (default): the agent only suggests; click **Validate** to create and
  confirm the purchase order, or **Refuse**. A suggestion that nobody answers is replaced by the next decision. *Auto*: the agent creates and confirms
  the order by itself. Above the maximum amount of Configuration > Settings, the order still waits for a person in Purchase.
- **Stop the agents**: give the product another method. To stop them all, archive the scheduled action *Demand Planning: daily decisions and orders of the
  agents* (Settings > Technical > Scheduled Actions, in developer mode).

## Demo in 5 minutes

For the database `db`, with its trained agents, its two comparisons, and the orders P00157 and P00158.

| Time | Where to click | What to show |
|---|---|---|
| 0:00 | **Forecast**, product *Filing Cabinet*, period **Monthly** | The app predicts what will sell, then says what to order. The sales, the predictions, and how close they were on months hidden from the model. |
| 0:50 | Same screen, **To order now** | From the prediction to a quantity: the Min, the Max, and what to order today. |
| 1:15 | **Replenishment > Products** | One line per product: its method, its stock, what to order. |
| 1:35 | In the list, **Details** of *Steel Stand Leg* | A calculated method: the Min and the Max, and in **Explanation** how they were obtained. |
| 2:10 | **Replenishment > Agent Decisions** | The other way: an agent that chooses a quantity each day. What it saw, what it decided, the order it created. |
| 2:45 | Open the decisions of P00157 then P00158 | One order was confirmed automatically; the other was above the limit of 4,000 and waits for a person. |
| 3:10 | **Reporting > Agents vs Min-Max** | First evaluation: 6 months that no policy had seen. The agents cost 42% to 44% less than a Min-Max tuned once. |
| 3:40 | Tab **Every Method, Recalculated Monthly** | The honest follow-up: with the costs and the real delays, the simple methods close most of the gap. The notice says why it is not a blind test. |
| 4:15 | Table **Recommended method** | A simple method for 8 components, an agent for 2, each with its reason. Nothing changes automatically. |

Do not click **Train** or **Evaluate** on an agent during the demo: a new training replaces the agent that was evaluated. **Decide Now** and
**Validate** create real orders.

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

The last lines must say `0 failed, 0 error(s)`: 207 tests. It takes about 6 minutes. Known exception:
`test_stock_is_limited_by_the_shelf_life` can fail by one unit (129 instead of 130). Do not restart `odoo20` meanwhile: the tests run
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
