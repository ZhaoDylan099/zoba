# Zoba
Repo for Zoba group trip planner - senior project

## Backend

The FastAPI backend manages group trips and shared expenses on the same PostGIS
database schema used by `data-pipeline/`. See [backend/README.md](backend/README.md)
for local setup, API contracts, and authentication configuration.

## Frontend

The React app in `frontend/` runs against the backend in **hybrid mode** by
default: accounts, trips, members, invites, voting, itinerary, tasks, packing,
expenses, settlement and the cost estimate are served by the FastAPI backend;
only visit-duration corrections still use the in-browser mock. See
[frontend/README.md](frontend/README.md) for setup, API modes, and the demo.

```powershell
docker compose up -d --build   # API + database
cd frontend; npm install; npm run dev   # app at http://localhost:5173
```

## Deploy for free

| Piece | Host (free tier) | Config in this repo |
|---|---|---|
| Database (Postgres + PostGIS) | [Neon](https://neon.tech) | `data-pipeline/db/schema.sql`, `places_seed.sql` |
| Backend (FastAPI, Docker) | [Render](https://render.com) web service | `render.yaml`, `backend/Dockerfile` |
| Frontend (Vite) | [Vercel](https://vercel.com) | `frontend/vercel.json` |

**1. Database (Neon)**

1. Create a project (Postgres 16, region AWS US East (Ohio)). Under **Connect**,
   turn off "Connection pooling" and copy the **direct** connection string; the
   backend's asyncpg driver doesn't work through the pooler.
2. Load the schema and places from your machine (needs `psql`):

   ```powershell
   $env:NEON_URL = "postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require"
   psql $env:NEON_URL -f data-pipeline/db/schema.sql
   psql $env:NEON_URL -f data-pipeline/db/places_seed.sql
   ```

   Expect 41 cities, 1640 places and 6673 opening-hours rows.

**2. Backend (Render)**

1. Push the branch to GitHub. In Render: **New → Blueprint**, pick the repo and
   branch; it reads `render.yaml`.
2. When asked for `DATABASE_URL`, enter the Neon string in asyncpg form:
   `postgresql+asyncpg://USER:PASSWORD@HOST/DBNAME?ssl=require`
   (scheme `postgresql+asyncpg://`, query only `ssl=require`).
   `JWT_SECRET_KEY` is generated for you.
3. Wait for the build (several minutes: it bakes in the embedding model), then
   open `https://<service>.onrender.com/healthz`. It should return `{"status":"ok"}`.

**3. Frontend (Vercel)**

1. If Render gave the service a different URL than `zoba-backend.onrender.com`,
   update the `/api` rewrite in `frontend/vercel.json` and push.
2. In Vercel: **Add New → Project**, import the repo, set **Root Directory** to
   `frontend` (Vite is detected), and add the environment variable
   `VITE_API_MODE=real`. Deploy.

The app calls `/api/...` on its own Vercel domain and Vercel forwards it to
Render, so no CORS setup is needed. The second rewrite serves `index.html` for
deep links like `/trips/<id>/itinerary`.

**Free-tier limits**

- Render's free service **sleeps after 15 idle minutes**; the first request
  after that takes ~30-60 s to wake it. Open `/healthz` before a demo.
- It has **512 MB of RAM**. Measured server memory on a 7-day trip: ~320 MiB
  after startup (embedding model loaded), unchanged by reads, route shapes and
  "Fast" solves; the "Optimized" (CP-SAT) solver adds memory per parallel
  worker, peaking at 606 MiB with the default 8. `render.yaml` therefore sets
  `CPSAT_WORKERS=1` (peak 437 MiB). If you need more headroom (several
  optimized solves at once), use a free host with more memory, e.g. an Oracle
  Cloud "Always Free" VM running `docker compose`.
- It also has only **~0.1 CPU**. With default settings the "Optimized" solver
  found no plan within its 10 s limit there (measured with
  `backend/scripts/bench_slow_cpu.py` under `docker run --cpus 0.1`), so
  `render.yaml` sets `CPSAT_PRESOLVE=false` and `CPSAT_MAX_CANDIDATES=30`. At
  0.1 CPU that beats greedy by 4-12% on 2-4 day trips. Whatever the host, the
  optimizer never returns less than the "Fast" (greedy) plan: if it finds
  nothing in time, or something worse, it returns the greedy plan and logs
  `GREEDY_FALLBACK`.
- Neon's free database scales to zero when idle and wakes on the next query.
- Route lines come from the free public OSRM servers, which rate-limit heavy
  use. Computed shapes are saved in the database, so each itinerary only
  fetches them once.
