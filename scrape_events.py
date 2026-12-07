#!/usr/bin/env python3
"""Collect upcoming events from configured public schedule pages and write JSON + ICS."""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, time, timezone
from pathlib import Path
import unicodedata
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "scripts/sources.json").read_text(encoding="utf-8"))
VENUE_DATA = json.loads((ROOT / "venue.json").read_text(encoding="utf-8"))
DEFAULT_VENUE = VENUE_DATA["venue"]
VENUES = VENUE_DATA.get("venues", {"palaverde": DEFAULT_VENUE})
ROME = ZoneInfo("Europe/Rome")

ITALIAN_MONTHS = {
    "gen": 1, "gennaio": 1,
    "feb": 2, "febbraio": 2,
    "mar": 3, "marzo": 3,
    "apr": 4, "aprile": 4,
    "mag": 5, "maggio": 5,
    "giu": 6, "giugno": 6,
    "lug": 7, "luglio": 7,
    "ago": 8, "agosto": 8,
    "set": 9, "settembre": 9,
    "ott": 10, "ottobre": 10,
    "nov": 11, "novembre": 11,
    "dic": 12, "dicembre": 12,
}


def get_venue(venue_id="palaverde"):
    return VENUES.get(venue_id, DEFAULT_VENUE)


def venue_fields(venue_id="palaverde"):
    v = get_venue(venue_id)
    return {
        "venueId": venue_id,
        "venue": v["name"],
        "location": f"{v['city']}, {v['province']}",
        "latitude": v.get("latitude"),
        "longitude": v.get("longitude"),
    }


def flatten(value):
    if isinstance(value, list):
        for item in value:
            yield from flatten(item)
    elif isinstance(value, dict):
        graph = value.get("@graph")
        if graph is not None:
            yield from flatten(graph)
        else:
            yield value


def is_event(obj):
    kind = obj.get("@type", [])
    if isinstance(kind, str):
        kind = [kind]
    return any(str(x).split("/")[-1].lower() == "event" for x in kind)


def normalized(value):
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", value).strip()


def cell_text(cell):
    """Read visible table text, falling back to image alt labels for team logos."""
    text = cell.get_text(" ", strip=True)
    if not text:
        text = " ".join(img.get("alt", "") for img in cell.select("img") if img.get("alt"))
    return re.sub(r"\s+", " ", text).strip()


def table_rows(soup, required_headers):
    """Yield (normalized header-to-index map, cell texts) for schedule table rows."""
    required = {normalized(header) for header in required_headers}
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        header_index = None
        headers = None
        for index, row in enumerate(rows):
            cells = row.find_all(["th", "td"], recursive=False)
            names = [normalized(cell_text(cell)) for cell in cells]
            if cells and (required.issubset(set(names)) or (row.find("th") and required.intersection(names))):
                header_index = index
                headers = names
                break
        if header_index is None:
            continue
        header_map = {name: index for index, name in enumerate(headers) if name}
        for row in rows[header_index + 1:]:
            cells = row.find_all(["th", "td"], recursive=False)
            texts = [cell_text(cell) for cell in cells]
            if texts:
                yield header_map, texts


def column(row, headers, name, fallback=None):
    """Get a table cell by a flexible, accent-insensitive header name."""
    index = next((i for header, i in headers.items() if name in header), fallback)
    return row[index] if index is not None and index < len(row) else ""


def event_date(text):
    match = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", text)
    if not match:
        return None
    try:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None


def kickoff_time(text, default="18:00"):
    match = re.search(r"\b(\d{1,2})[:.](\d{2})\b", text)
    if not match:
        return default
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return default
    return f"{hour:02d}:{minute:02d}"


def local_start(day, hour_minute):
    hour, minute = map(int, hour_minute.split(":"))
    return datetime.combine(day, time(hour, minute), tzinfo=ROME).isoformat()


def upcoming(day, today):
    return day is not None and day >= today


def extract_trevisobasket(page, source):
    """Read home match cards from Treviso Basket's static 2026/27 schedule."""
    soup = BeautifulSoup(page, "html.parser")
    today = datetime.now(ROME).date()
    records = []
    home_prefix = "Nutribullet Treviso Basket vs "
    v_fields = venue_fields(source.get("venueId", "palaverde"))

    for heading in soup.find_all(["h2", "h3", "h4", "h5"]):
        matchup = re.sub(r"\s+", " ", heading.get_text(" ", strip=True)).strip()
        if not matchup.startswith(home_prefix):
            continue

        context_text = matchup
        for parent in heading.parents:
            if parent.name in {"body", "html"}:
                break
            candidate = parent.get_text(" ", strip=True)
            if len(candidate) > 1200:
                break
            if event_date(candidate):
                context_text = candidate
                break

        day = event_date(context_text)
        if not upcoming(day, today):
            continue
        round_match = re.search(r"\(\s*(\d{1,2}\s*°\s*Giornata)\s*\)", context_text, flags=re.IGNORECASE)
        round_label = round_match.group(1).strip() if round_match else ""
        time_match = re.search(r"\b(\d{1,2}):(\d{2})\b", context_text)
        if time_match:
            kickoff = kickoff_time(time_match.group(0), "18:00")
        else:
            kickoff = "20:00" if day.weekday() == 0 else "18:00"

        away_team = matchup[len(home_prefix):].strip()
        if not away_team:
            continue
        records.append({
            "title": f"Nutribullet Treviso Basket vs {away_team}",
            "startDate": local_start(day, kickoff),
            "description": round_label,
            "category": "basket",
            **v_fields,
            "ticketUrl": "https://www.vivaticket.com/it/search?q=Treviso%20Basket",
            "sourceUrl": source["url"],
        })
    return records


def extract_imoco(page, source):
    soup = BeautifulSoup(page, "html.parser")
    today = datetime.now(ROME).date()
    records = []
    home_prefix = "prosecco doc a.carraro imoco volley vs"
    v_fields = venue_fields(source.get("venueId", "palaverde"))

    for headers, row in table_rows(soup, ["data", "partita", "risultati", "competizione"]):
        date_text = column(row, headers, "data", fallback=0)
        match = column(row, headers, "partita", fallback=1)
        result = column(row, headers, "risultati", fallback=2)
        competition = column(row, headers, "competizione", fallback=3)
        day = event_date(date_text + " " + " ".join(row))
        match_normalized = normalized(match)
        if not match_normalized.startswith(home_prefix) or not upcoming(day, today):
            continue
        if re.search(r"\(\s*(?!ore\b)[^)]*[A-Za-zÀ-ÿ]", match, flags=re.IGNORECASE):
            continue
        time_match = re.search(r"\b(\d{1,2}):(\d{2})\b", result)
        if time_match:
            kickoff = kickoff_time(time_match.group(0))
        else:
            ore_match = re.search(r"\(\s*ore\s*(\d{1,2})[.:](\d{2})\s*\)", match, flags=re.IGNORECASE)
            kickoff = f"{int(ore_match.group(1)):02d}:{ore_match.group(2)}" if ore_match else kickoff_time(match)
        away = re.sub(r"^.*?\bvs\b", "", match, count=1, flags=re.IGNORECASE)
        away = re.sub(r"\(\s*ore\s*\d{1,2}[.:]\d{2}\s*\)", "", away, flags=re.IGNORECASE).strip(" -–|·")
        if not away:
            continue
        records.append({
            "title": f"Prosecco DOC A.Carraro Imoco Volley vs {away}",
            "startDate": local_start(day, kickoff),
            "description": competition,
            "category": "volley",
            **v_fields,
            "ticketUrl": "https://www.vivaticket.com/it/search?q=Imoco%20Volley",
            "sourceUrl": source["url"],
        })
    return records


def extract_benettonrugby(page, source):
    """Read Stadio Monigo home matches from Benetton Rugby's Prima Squadra calendar."""
    soup = BeautifulSoup(page, "html.parser")
    today = datetime.now(ROME).date()
    records = []
    v_fields = venue_fields(source.get("venueId", "monigo"))

    # Track current month/year section headings (e.g., "Dicembre 2026", "Gennaio 2027")
    current_year = today.year
    current_month = today.month
    seen = set()

    for node in soup.find_all(["h1", "h2", "h3", "h4", "div", "li", "article"]):
        text = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
        if not text:
            continue

        # Detect month/year section header
        if len(text) <= 30:
            m_header = re.fullmatch(r"([A-Za-zÀ-ÿ]+)\s+(20\d{2})", text)
            if m_header:
                m_num = ITALIAN_MONTHS.get(normalized(m_header.group(1)))
                if m_num:
                    current_month = m_num
                    current_year = int(m_header.group(2))
                    continue

        # Match individual fixture blocks containing "Stadio Monigo" and "Benetton Rugby vs <Opponent>"
        if len(text) > 450 or "stadio monigo" not in text.lower():
            continue
        vs_match = re.search(
            r"Benetton Rugby\s+vs\s+(?:[A-Z]{2,4}\s+)?([A-Za-z0-9À-ÿ' .&-]+?)(?:\s+(?:Hospitality|Acquista|Biglietti|\d{1,2}\s*-\s*\d{1,2})|$)",
            text,
            flags=re.IGNORECASE,
        )
        if not vs_match:
            continue
        date_match = re.search(r"\b(\d{1,2})\s+([A-Za-zÀ-ÿ]{3,10})\b", text)
        if not date_match:
            continue
        day_num = int(date_match.group(1))
        month_num = ITALIAN_MONTHS.get(normalized(date_match.group(2)))
        if not month_num:
            continue

        year_num = current_year
        if month_num < current_month and (current_month - month_num) >= 6:
            year_num += 1
        try:
            day = date(year_num, month_num, day_num)
        except ValueError:
            continue
        if not upcoming(day, today):
            continue

        away = vs_match.group(1).strip(" -–|·")
        if not away or normalized(away).startswith("benetton"):
            continue
        kickoff = kickoff_time(text, "18:30")
        comp_match = re.search(
            r"(United Rugby Championship|EPCR CHALLENGE CUP|Amichevole|URC)",
            text,
            flags=re.IGNORECASE,
        )
        competition = comp_match.group(1).title() if comp_match else "Rugby"
        if "epcr" in competition.lower():
            competition = "EPCR Challenge Cup"

        dedup_key = (day.isoformat(), normalized(away))
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        records.append({
            "title": f"Benetton Rugby vs {away}",
            "startDate": local_start(day, kickoff),
            "description": competition,
            "category": "rugby",
            **v_fields,
            "ticketUrl": "https://benettonrugby.it/tickets/biglietti-partite/",
            "sourceUrl": source["url"],
        })
    return records


def extract_trevisofbc(page, source):
    """Read Stadio Omobono Tenni home matches from Treviso FBC's Serie C calendar."""
    soup = BeautifulSoup(page, "html.parser")
    today = datetime.now(ROME).date()
    records = []
    v_fields = venue_fields(source.get("venueId", "tenni"))
    seen = set()

    for row in soup.find_all("tr"):
        cells = [cell_text(c) for c in row.find_all(["th", "td"])]
        if len(cells) < 3:
            continue
        row_text = " | ".join(cells)
        # Match DD/MM date format used in Tuttocampo team calendar
        dm_match = re.search(r"\b(\d{2})/(\d{2})(?:/(\d{4}))?\b", row_text)
        if not dm_match:
            continue
        day_num, month_num = int(dm_match.group(1)), int(dm_match.group(2))
        if dm_match.group(3):
            year_num = int(dm_match.group(3))
        else:
            # Season spans Aug-Dec (current/previous year) and Jan-Jun (following year)
            year_num = today.year + 1 if (today.month >= 7 and month_num <= 6) else today.year
            if today.month <= 6 and month_num >= 7:
                year_num = today.year - 1
        try:
            day = date(year_num, month_num, day_num)
        except ValueError:
            continue
        if not upcoming(day, today):
            continue

        # Identify home games where "Treviso" appears before the opponent
        teams = [c.strip(" -–|") for c in cells if re.search(r"[A-Za-zÀ-ÿ]{3,}", c) and "info" not in c.lower() and not re.search(r"\d{2}/\d{2}", c)]
        if len(teams) < 2:
            continue
        home_team, away_team = teams[0], teams[1]
        if normalized(home_team) != "treviso":
            continue

        round_num = next((c.strip() for c in cells if re.fullmatch(r"\d{1,2}", c.strip())), "")
        description = f"Serie C · {round_num}° Giornata" if round_num else "Serie C"
        kickoff = kickoff_time(row_text, "14:30")

        dedup_key = (day.isoformat(), normalized(away_team))
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        records.append({
            "title": f"Treviso FBC vs {away_team}",
            "startDate": local_start(day, kickoff),
            "description": description,
            "category": "calcio",
            **v_fields,
            "ticketUrl": "https://trevisocalcio.tv/biglietteria-e-accrediti/",
            "sourceUrl": source["url"],
        })
    return records


def extract_jsonld(page, source):
    soup = BeautifulSoup(page, "html.parser")
    records = []
    v_fields = venue_fields(source.get("venueId", "palaverde"))
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or tag.get_text())
        except (ValueError, TypeError):
            continue
        for obj in flatten(data):
            if not is_event(obj):
                continue
            loc = obj.get("location") or {}
            loc_name = loc.get("name", "") if isinstance(loc, dict) else str(loc)
            address = loc.get("address", {}) if isinstance(loc, dict) else {}
            addr_text = " ".join(str(address.get(k, "")) for k in ("streetAddress", "addressLocality")) if isinstance(address, dict) else str(address)
            text = f"{loc_name} {addr_text} {obj.get('name', '')}".lower()
            terms = CONFIG.get("venue_match_terms", [])
            if terms and not any(term.lower() in text for term in terms):
                continue
            start = obj.get("startDate")
            if not obj.get("name") or not start:
                continue
            offers = obj.get("offers", {})
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            records.append({
                "title": obj["name"], "startDate": start,
                "endDate": obj.get("endDate"),
                "description": obj.get("description", ""),
                "category": source.get("category", "concert"),
                **v_fields,
                "venue": loc_name or v_fields["venue"],
                "location": addr_text or v_fields["location"],
                "ticketUrl": offers.get("url") or obj.get("url") or source["url"],
                "sourceUrl": obj.get("url") or source["url"],
            })
    return records


def extract(page, source):
    parser = source.get("parser", "jsonld")
    parsers = {
        "trevisobasket": extract_trevisobasket,
        "imoco": extract_imoco,
        "benettonrugby": extract_benettonrugby,
        "trevisofbc": extract_trevisofbc,
        "jsonld": extract_jsonld,
    }
    if parser not in parsers:
        raise ValueError(f"Unsupported parser '{parser}' for {source.get('name', source['url'])}")
    return parsers[parser](page, source)


def fetch_source(source):
    url = source["url"]
    if not urlparse(url).scheme.startswith("http"):
        raise ValueError(f"Not an HTTP(S) URL: {url}")
    req = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; TrevisoEventCalendar/1.0; +https://github.com)",
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
        },
    )
    with urlopen(req, timeout=25) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status} for {url}")
        return response.read().decode(response.headers.get_content_charset() or "utf-8", errors="replace")


def ics_escape(value):
    return str(value or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics_date(value):
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y%m%d")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def write_ics(events):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Treviso Sport Eventi//IT", "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for event in events:
        title = title_text(event["title"])
        v = get_venue(event.get("venueId", "palaverde"))
        uid = re.sub(r"[^a-zA-Z0-9]+", "-", title).strip("-").lower() + "-" + event["startDate"][:10] + "@treviso-eventi"
        start_property = "DTSTART;VALUE=DATE" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", event["startDate"]) else "DTSTART"
        lines += [
            "BEGIN:VEVENT",
            f"UID:{ics_escape(uid)}",
            f"DTSTAMP:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
            f"{start_property}:{ics_date(event['startDate'])}",
        ]
        if event.get("endDate"):
            end_property = "DTEND;VALUE=DATE" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", event["endDate"]) else "DTEND"
            lines.append(f"{end_property}:{ics_date(event['endDate'])}")
        loc_str = f"{event.get('venue', v['name'])}, {v['address']}, {v['city']}"
        lines += [
            f"SUMMARY:{ics_escape(title)}",
            f"LOCATION:{ics_escape(loc_str)}",
            f"DESCRIPTION:{ics_escape(title_text(event.get('description', '')))}",
            f"URL:{ics_escape(event.get('ticketUrl', ''))}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def parse_local_datetime(value):
    """Parse an ISO start value; naive values are treated as Europe/Rome local time."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("startDate must be a non-empty ISO 8601 string")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid ISO 8601 startDate: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ROME)
    return parsed


def title_text(value):
    if isinstance(value, dict):
        value = value.get("it") or value.get("en") or next(iter(value.values()), "")
    return re.sub(r"\s+", " ", str(value or "")).strip()


def event_key(event):
    title = normalized(title_text(event.get("title", "")))
    start = parse_local_datetime(event["startDate"]).astimezone(ROME).isoformat(timespec="minutes")
    return title, start


def load_manual_events():
    """Load valid, non-past manual events while preserving the frontend event shape."""
    path = ROOT / "scripts/manual_events.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("scripts/manual_events.json must contain a JSON array")

    today = datetime.now(ROME).date()
    records = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"Manual event at index {index} must be an object")
        title = item.get("title")
        if not title_text(title):
            raise ValueError(f"Manual event at index {index} is missing a title")
        start_value = item.get("startDate")
        start = parse_local_datetime(start_value)
        if start.astimezone(ROME).date() < today:
            continue

        v_id = item.get("venueId", "palaverde")
        v_fields = venue_fields(v_id)
        event = {
            "title": title,
            "startDate": start_value.strip(),
            "description": item.get("description", ""),
            "category": item.get("category", "concert"),
            **v_fields,
            "venue": item.get("venue", v_fields["venue"]),
            "location": item.get("location", v_fields["location"]),
            "ticketUrl": item.get("ticketUrl", ""),
            "sourceUrl": item.get("sourceUrl", "manual"),
        }
        if item.get("endDate"):
            event["endDate"] = item["endDate"]
        records.append(event)
    return records


def main():
    manual_events = load_manual_events()
    results, failures = [], []
    for source in CONFIG["sources"]:
        try:
            found = extract(fetch_source(source), source)
            print(f"{source['name']}: {len(found)} event(s)")
            results.extend(found)
        except Exception as exc:
            failures.append(f"{source['name']}: {exc}")
            print(f"Warning: {failures[-1]}", file=sys.stderr)

    unique = {}
    for event in results:
        key = event_key(event)
        unique[key] = event
    for event in manual_events:
        unique[event_key(event)] = event
    events = sorted(unique.values(), key=lambda x: x["startDate"])
    payload = {"updatedAt": datetime.now(timezone.utc).isoformat(), "events": events, "sourceFailures": failures}
    (ROOT / "events.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (ROOT / "events.ics").write_text(write_ics(events), encoding="utf-8", newline="")
    print(f"Wrote {len(events)} unique events to events.json and events.ics")
    if failures and not events:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())