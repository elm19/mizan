# Replenishment by reinforcement learning in Odoo 20

Agents trained with DQN and PPO decide each day how much to buy, from the stock, the demand and the vendor delays found in
Odoo. Their decisions become requests for quotation and purchase orders. A screen compares them with a static Min-Max policy.

- [docs/RAPPORT.md](docs/RAPPORT.md): the report, in French (method, results, limits)
- [docs/PROGRESS.md](docs/PROGRESS.md): technical notes, decisions and evaluation protocol

| Folder | Content |
|---|---|
| `addons/stock_demand_forecast` | the application: forecasts, simulator, agents, orders, comparison |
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

1. **Demand Planning > Purchasing > Replenishment Agents > New**: choose a component (code `DEMO-COMP-…`) and an algorithm, then click **Train**.
   One agent takes about 1 to 2 minutes, in the background.
2. To compare, train DQN **and** PPO for the same component. Select them in the list and click **Evaluate**. Each component is trained again
   with 4 other seeds and simulated 300 times: about 15 minutes with 10 at once on 12 cores. By default, 3 run at a time.

## Daily use

- **Choose the method**: Demand Planning > Products, method **Reinforcement Learning**, then the agent.
- **Orders**: a scheduled action decides every day at 3:00. **Decide and Order** does the same at once. A product is ordered at most
  once a day, and the Min/Max scheduler of Odoo leaves these products alone.
- **Automatic confirmation**: Demand Planning > Configuration > Settings. Off by default; above the maximum amount, a person
  must confirm.
- **Stop**: give the product another method. To stop them all, archive the scheduled action *Demand Planning: daily decisions and orders of the
  agents* (Settings > Technical > Scheduled Actions, in developer mode).

## Demo in 5 minutes

For the database `db` as it was left on 2026-12-19, with trained agents, an evaluation, and the orders P00157 and P00158.

| Time | Where to click | What to show |
|---|---|---|
| 0:00 | **Purchasing > Replenishment Agents**, open *LED Module · PPO* | The agent learnt in a simulator built from the real demand and delays. Show the learning curve. |
| 0:45 | **Products**, filter *Reinforcement Learning* | Four components are managed by an agent instead of a minimum and a maximum. |
| 1:15 | Click **Decide and Order** | The agents read the stock of today. If they have already decided today, nothing more is ordered. |
| 1:45 | **Purchasing > Decisions of the Agents**, open a line | What the agent saw, the quantity, the agent used, the order. |
| 2:15 | Open the one of the *Cabinet Lock* (19 Dec) | The safety net: the agent was not reliable there, so the Min-Max decided. |
| 2:45 | **Open the Order** (P00157), then P00158 | P00157 was confirmed automatically; P00158 was above the limit of 4,000 and waits for a person. |
| 3:30 | **Analysis > Agents vs Min-Max** | The costs on 6 months that no policy had seen. Read the line "Without Steel Tube": it changes the conclusion. |
| 4:15 | Click *LED Module*, then *Steel Tube* in the last table | Stable demand: the Min-Max wins. Demand that doubles: the agents win. |
| 4:40 | **More Irregular Delays** | DQN resists best when the vendors become less reliable. |

Do not click **Train** or **Evaluate** during the demo: a new training replaces the agent that was evaluated.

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

The last lines must say `0 failed, 0 error(s)`: 141 tests, of which Odoo may announce 143. It takes about 3 minutes. Do not restart `odoo20` meanwhile: the tests run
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
