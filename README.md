# Skateboard Manufacturing Production Line

This project simulates a four-stage skateboard assembly line using Python. It includes a Tkinter HMI, explicit defect detection, InfluxDB metrics, Grafana dashboards, Docker deployment, and automated unit tests.

## Components

1. Deck
2. Trucks
3. Wheels
4. Bearings

Each component has a maker and quality-control station. Accepted components enter a bin. The assembly station combines all four parts, and the finished skateboard passes final inspection, packaging, and shipping.

## Run locally

```powershell
python prod.py
python hmi.py
```

Run unit tests:

```powershell
python -m unittest discover -s tests -v
```

## Run InfluxDB and Grafana

Docker must be installed and running:

```powershell
docker compose up -d
```

Open Grafana at http://localhost:3000 and sign in with `admin` / `skateboard-grafana`. The imported dashboard is named **Skateboard Production Line**.

Open InfluxDB at http://localhost:8086 with:

- Username: `admin`
- Password: `skateboard-admin`
- Organization: `skateboard`
- Bucket: `production`
- Token: `skateboard-super-secret-token`

The HMI sends `machine` measurements containing machine state, shipped parts, rejects, and temperature. Grafana's provisioned datasource and dashboard load automatically.

## Stop the stack

```powershell
docker compose down
```
