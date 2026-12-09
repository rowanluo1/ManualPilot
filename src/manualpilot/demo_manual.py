"""Create a self-authored fictional PDF for local ingestion demonstrations (no OEM material)."""
from pathlib import Path

import pymupdf

PAGES = [
    ("MP-DEMO-24 Output Specifications", """FICTIONAL TRAINING DOCUMENT - NOT FOR EQUIPMENT OPERATION

Model: MP-DEMO-24. This fictional controller has two output groups.
The high-speed output overcurrent trip level is between 4 A and 8 A.
When the high-speed outputs trip, the common terminal indicator turns red.
The trip condition is not reported to the CPU. Switch off the training supply
before inspecting the output wiring. These invented values are only for testing
document ingestion, source retrieval, and citation navigation in ManualPilot."""),
    ("MP-DEMO-24 Operating Conditions", """FICTIONAL TRAINING DOCUMENT - NOT FOR EQUIPMENT OPERATION

Model: MP-DEMO-24. The nominal training supply is 24 V DC.
The fictional ambient operating range is 0 to 40 degrees Celsius.
If ambient temperature exceeds 40 degrees Celsius, stop the demonstration.
This document does not specify a derating curve. Do not infer intermediate limits.
The training cable must be disconnected before replacing the demonstration module.
These invented conditions are intended to exercise page-bounded retrieval and
traceable evidence selection, without distributing a manufacturer's manual."""),
    ("MP-DEMO-24 Installation Notes", """FICTIONAL TRAINING DOCUMENT - NOT FOR EQUIPMENT OPERATION

Model: MP-DEMO-24. Mount the fictional training unit on a practice panel.
The training terminal named DEMO-COM is shared by the two output groups.
This example does not define wire gauge, tightening torque, or installation clearances.
Questions about those values should remain unanswered unless another valid source
is provided. Page numbers in ManualPilot refer to physical PDF pages.
The document contains selectable text and three pages, so users can exercise
local upload, duplicate detection, text indexing, and original-page browsing."""),
]


def create(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError("Preserve existing demonstration PDF: " + str(path))
    with pymupdf.open() as pdf:
        for title, body in PAGES:
            page = pdf.new_page()
            page.insert_text((50, 55), title, fontsize=17)
            page.insert_text((50, 95), body, fontsize=11)
        pdf.set_metadata({"title": "ManualPilot Fictional Training Manual", "author": "ManualPilot example"})
        pdf.save(path)
    return path
