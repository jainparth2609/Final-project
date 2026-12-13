"""Generate a submission-ready PDF from the project report text."""

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak


OUTPUT = "123456789_Lastname_AP.pdf"

sections = [
    ("Introduction", [
        "This project implements a simulated skateboard manufacturing production line.",
        "A skateboard is assembled from four main components: a deck, a pair of trucks, wheels, and bearings.",
        "The line demonstrates making components, inspecting them, buffering accepted parts, assembly, final quality control, packaging and shipping.",
    ]),
    ("System concept", [
        "Deck, trucks, wheels and bearings makers create serial-numbered components and assign simulated quality.",
        "Component quality-control stations reject defective parts before they enter the bins.",
        "The assembly station combines one complete set of each component.",
        "Final quality control checks completeness and assembly quality.",
        "Packaging marks accepted skateboards for shipping.",
    ]),
    ("Defect logic", [
        "Defects are introduced probabilistically in component makers and assembly.",
        "A component reject occurs when Quality.DEFECTIVE is assigned.",
        "Deck defects include warp, crack and incorrect length.",
        "Truck defects include loose geometry, a bent hanger and damaged mounting holes.",
        "Wheel defects include being out of round, tread cracks and incorrect hardness.",
        "Bearing defects include corrosion, excessive clearance and seal damage.",
        "Assembly defects include truck misalignment, wheel mounting faults and loose bearing fits.",
    ]),
    ("Frontend HMI", [
        "The Tkinter HMI provides Start, Stop and Reset controls.",
        "Counters show shipped boards and rejected items.",
        "A pipeline diagram highlights the active station.",
        "The rejection table records item, station and reason.",
        "Production runs in a daemon thread and HMI events pass through a thread-safe queue.",
    ]),
    ("Database and dashboard", [
        "Docker Compose starts InfluxDB and Grafana.",
        "Python writes machine, parts_produced, rejects and temperature fields.",
        "Grafana loads a provisioned Flux datasource and the Skateboard Production Line dashboard.",
        "The dashboard refreshes every five seconds.",
    ]),
    ("Implementation and tests", [
        "The backend uses Python dataclasses, enums, an abstract station interface and composition.",
        "Unit tests cover complete boards, defective components, incomplete boards and the four component names.",
        "Run python -m unittest discover -s tests -v.",
        "Run python hmi.py for the graphical frontend.",
        "Run docker compose up -d for InfluxDB and Grafana.",
    ]),
    ("Git, Docker and AI tools", [
        "Git provides source version control.",
        "Docker provides reproducible database and dashboard infrastructure.",
        "Grafana and InfluxDB configuration is stored with the source.",
        "AI was used to scaffold the architecture and deployment files.",
        "Generated code was verified for imports, runtime behavior and assignment coverage.",
    ]),
    ("Conclusion", [
        "The implementation meets the requirements with Python logic, HMI controls, explicit defect reasons, InfluxDB and Grafana.",
        "Its weakness is that quality decisions are simulated rather than sensor-driven.",
        "Further work could add SCADA alarms, maintenance management, authentication, OEE and real sensor integration.",
        "A real deployment would require safety interlocks, calibrated measurements, audit logs and cybersecurity controls.",
    ]),
]


def build_pdf():
    doc = SimpleDocTemplate(
        OUTPUT,
        pagesize=A4,
        rightMargin=2 * cm,
        leftMargin=2 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.8 * cm,
        title="123456789_Lastname_AP",
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="ReportTitle",
        parent=styles["Title"],
        textColor=colors.HexColor("#d94a20"),
        fontSize=22,
        leading=27,
        alignment=TA_LEFT,
    ))
    styles.add(ParagraphStyle(
        name="ReportHeading",
        parent=styles["Heading1"],
        textColor=colors.HexColor("#d94a20"),
        fontSize=16,
        leading=20,
        spaceBefore=10,
        spaceAfter=8,
    ))
    styles.add(ParagraphStyle(
        name="ReportBody",
        parent=styles["BodyText"],
        fontSize=11,
        leading=15,
        spaceAfter=7,
    ))

    story = [
        Paragraph("Advanced Programming Project", styles["ReportTitle"]),
        Paragraph("123456789_Lastname_AP", styles["Heading2"]),
        Spacer(1, 0.5 * cm),
        Paragraph("Skateboard Manufacturing Production Line", styles["Heading2"]),
        Spacer(1, 1 * cm),
    ]

    for index, (heading, paragraphs) in enumerate(sections):
        if index:
            story.append(PageBreak())
        story.append(Paragraph(heading, styles["ReportHeading"]))
        for text in paragraphs:
            story.append(Paragraph(text, styles["ReportBody"]))

    doc.build(story)
    print(f"Generated {OUTPUT}")


if __name__ == "__main__":
    build_pdf()
