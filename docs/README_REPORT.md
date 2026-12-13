# 123456789_Lastname_AP

## 1. Introduction

This project implements a simulated skateboard manufacturing production line. A skateboard is assembled from four main components: a deck, a pair of trucks, wheels, and bearings. The line demonstrates a complete industrial workflow: make each component, inspect it, place good components in buffers, assemble a skateboard, perform final inspection, package it, and ship it.

The product is suitable for an applied production-line simulation because each component can have a measurable manufacturing defect and every stage can record a result. The concept remains physically realistic: decks can be warped or cracked, truck geometry can be incorrect, wheels can be out of round or cracked, and bearings can have corrosion or seal damage.

## 2. System concept

The line contains the following stages:

1. **Deck, trucks, wheels and bearings makers** create component serial numbers and assign simulated quality.
2. **Component quality control** rejects defective parts before they enter the bins.
3. **Four component bins** hold accepted parts until they are available for assembly.
4. **Assembly** combines one deck, one truck set, one wheel set and one bearing set.
5. **Final quality control** checks completeness and assembly quality.
6. **Packaging** marks accepted boards ready for shipment.
7. **Shipping** adds the board to the produced-skateboard count.

The backend uses dataclasses and enums to represent parts and states. Station classes share an abstract interface, while the `ProductionLine` class coordinates the stations.

## 3. Defect logic

Defects are introduced probabilistically in component makers and assembly. A component reject is triggered when `Quality.DEFECTIVE` is assigned. The rejection reason is stored with the component and copied into the HMI rejection log.

Examples include deck warp, deck crack, bent truck hangers, out-of-round wheels, bearing corrosion, truck misalignment and wheel mounting faults.

## 4. Frontend HMI

The Tkinter HMI provides Start, Stop and Reset controls. Counters show shipped boards and rejected items. A pipeline diagram highlights the active maker, inspection, bin or downstream station. The rejection table records item, station and reason.

The HMI runs the production loop in a daemon thread and receives events through a thread-safe queue.

## 5. Database and dashboard

Docker Compose starts InfluxDB and Grafana. The Python backend writes a `machine` measurement with machine state, shipped parts, rejects and temperature.

Grafana loads a Flux datasource and a preconfigured Skateboard Production Line dashboard. The dashboard refreshes every five seconds.

## 6. Tests and execution

Unit tests cover a complete board, a defective component with a recorded reason, an incomplete board, and the four required component types.

```powershell
python -m unittest discover -s tests -v
python hmi.py
docker compose up -d
```

## 7. Version control and Docker

Git is used for source control and Docker Compose provides reproducible database and dashboard infrastructure. Docker volumes preserve InfluxDB and Grafana data. Grafana configuration is stored in the source tree and provisioned automatically.

## 8. AI use

AI tools were used to create source code, structure the project, and draft documentation. The relevant prompts and corrections are included in the AI appendix.

AI benefits included faster scaffolding, a consistent station pattern, and rapid generation of test and deployment configuration. The generated code was checked for imports, defects, HMI threading, Docker credentials and unit behavior.

## 9. Conclusion

The implementation meets the assignment by providing Python backend logic, a Tkinter frontend, InfluxDB storage, Grafana visualization, at least four product stages, explicit rejection reasons, and start/stop/reset controls.

Weaknesses include simulated rather than sensor-based quality decisions, no persistent relational product history, and limited fault-injection controls. Further development could add a complete SCADA alarm model, authentication, OEE calculations, maintenance records, and REST/API access.
