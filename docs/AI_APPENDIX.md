# AI Appendix

## Prompt 1

**Prompt:** "Use the other project as a reference. Create a Python production-line backend and Tkinter HMI for a skateboard line with deck, trucks, wheels and bearings. Include four stages, Start/Stop/Reset, explicit defect reasons and InfluxDB metrics."

**Relevant output:** Initial station classes, skateboard dataclasses, thread event protocol and Docker configuration.

**Corrections:** Replaced the reference ballpen names with skateboard components, added component-specific defect reasons, improved Stop behavior and checked that empty bins are refilled before assembly. Verified that the HMI does not call Tkinter widgets from its worker thread.

## Prompt 2

**Prompt:** "Add unit tests and Docker Compose for InfluxDB and Grafana. Grafana should load a preconfigured datasource and skateboard dashboard."

**Relevant output:** Compose services, datasource provisioning, dashboard JSON and unittest cases.

**Corrections:** Confirmed Flux queries and line-protocol field types, and kept Docker credentials consistent across Python, InfluxDB and Grafana configuration.

## Benefits

AI was useful for rapid project scaffolding and identifying a consistent architecture. Human verification was still required for runtime behavior, Windows paths, dependencies and the exact assignment requirements.
