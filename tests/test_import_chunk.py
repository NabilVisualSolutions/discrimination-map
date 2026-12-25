"""The chunk reader: layouts, vague dates, and day/month mix-ups."""
import importlib.util
import os
from datetime import date

import pytest

_p = os.path.join(os.path.dirname(__file__), "..", "scripts", "import_chunk.py")
_spec = importlib.util.spec_from_file_location("import_chunk", _p)
ic = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ic)
TODAY = date(2026, 12, 25)

HTML = """<h1>List</h1><div class="panel"><h3>September 2026</h3>
<div class="incident"><h4>Slurs &amp; threats on a tram</h4>
<div class="meta">Location: Lichtenberg / Potsdamer Platz | Date: 2026-12-09 | Type: Transphobic attack</div>
<div>Source: Berliner Register <a href="https://www.berliner-register.de/chronik">vorfalls-chronik</a></div></div>
<div class="incident"><h4>Second entry</h4><div class="meta">Location: Speyer | Date: 2026-09-21 | Type: Letter</div></div></div>"""


def test_html_layout_and_a_month_heading_that_exposes_a_swapped_date():
    a, b = ic.read(HTML, TODAY)
    assert a["title"] == "Slurs & threats on a tram" and a["place"] == "Lichtenberg / Potsdamer Platz"
    assert a["kind"] == "Transphobic attack" and a["links"] == ["https://www.berliner-register.de/chronik"]
    assert a["date"] == "2026-09-12" and "mixed up" in a["note"]
    assert b["date"] == "2026-09-21" and "note" not in b


@pytest.mark.parametrize("given,want,note", [
    ("12.09.2026", "2026-09-12", ""),                       # German order is never in doubt
    ("2026-09-12", "2026-09-12", "Check day and month"),    # no proof either way: keep it, say so
    ("2026-12-09", "2026-12-09", "could also be 2026-09-12"),
    ("2027-01-02", None, "has not come yet"),
    ("2026-01-21", "2026-01-21", ""),
    ("Late October 2026", "2026-10", "Only the month"),
    ("2026-12-19/20", "2026-12-19", "Night or range"),
    ("2026-11-19 and 2026-11-21", "2026-11-19", "maybe several incidents"),
    ("2026-11-19 (media report)", "2026-11-19", "date of the article"),
    ("3. Oktober 2026", "2026-10-03", ""),
    ("October 3, 2026", "2026-10-03", ""),
    ("last summer", None, "as given"),
    ("", None, "No date"),
])
def test_dates(given, want, note):
    day, said = ic.read_date(given, None, TODAY)
    assert day == want and note in said and (note or not said)


def test_a_future_date_that_is_a_mix_up_is_put_right():
    assert ic.read_date("2026-12-11", None, date(2026, 11, 30))[0] == "2026-11-12"


def test_numbered_text_with_entities():
    items = ic.read("""Here are the attacks:

1. Attack on a kebab shop
Date: 12.09.2026
Location: Berlin-Neuk&#246;lln
Description: Three men shouted &amp;#34;out&amp;#34; and broke
a window.
Link: https://www.berliner-register.de/vorfall/abc-1/

2) **Slurs in a park**
**Date:** 2026-08-30
**Location:** Leipzig
""", TODAY)
    assert [i["title"] for i in items] == ["Attack on a kebab shop", "Slurs in a park"]
    assert items[0]["summary"] == 'Three men shouted "out" and broke a window.' and items[0]["place"] == "Berlin-Neukölln"
    assert items[0]["links"] == ["https://www.berliner-register.de/vorfall/abc-1/"] and items[0]["date"] == "2026-09-12"
    assert items[1]["date"] == "2026-08-30" and items[1]["place"] == "Leipzig"


def test_csv_and_links():
    rows = ic.read("title;date;place;url\nWindows broken;01.02.2026;Halle;https://a.example/1\n", TODAY)
    assert rows == [{"title": "Windows broken", "date": "2026-02-01", "place": "Halle", "links": ["https://a.example/1"]}]
    links = ic.read("https://a.example/1\n- https://b.example/2\n", TODAY)
    assert [i["links"] for i in links] == [["https://a.example/1"], ["https://b.example/2"]]
