"""Deterministic relative-date and weekday anchoring (pure Python, zero LLM date math)."""
import datetime
import re

WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}
NUM_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def parse_session_date(dt_str: str) -> datetime.date | None:
    s = str(dt_str or "").strip()
    if not s:
        return None
    m_iso = re.search(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", s)
    if m_iso:
        try:
            return datetime.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            pass
    for pat, fmts in (
        (r"(\d{1,2})\s+([A-Za-z]{3,9}),?\s+(\d{4})", ("%d %B %Y", "%d %b %Y")),
        (r"([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})", ("%B %d %Y", "%b %d %Y")),
    ):
        m = re.search(pat, s)
        if m:
            for fmt in fmts:
                try:
                    return datetime.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", fmt).date()
                except ValueError:
                    continue
    return None


def _shift_month(d: datetime.date, delta_m: int) -> str:
    tot = (d.year * 12 + (d.month - 1)) + delta_m
    y2, m2 = divmod(tot, 12)
    return datetime.date(y2, m2 + 1, 1).strftime("%B %Y")


def anchor_exact_calendar(text: str, dt_str: str) -> str:
    d = parse_session_date(dt_str)
    if not d:
        return text
    low, cues = text.lower(), []
    if "yesterday" in low:
        cues.append(f"yesterday={(d - datetime.timedelta(days=1)).strftime('%d %B %Y')}")
    if "tomorrow" in low:
        cues.append(f"tomorrow={(d + datetime.timedelta(days=1)).strftime('%d %B %Y')}")
    if "last week" in low or "a week ago" in low:
        cues.append(f"last week={(d - datetime.timedelta(days=7)).strftime('%d %B %Y')} (week before {d.strftime('%d %B %Y')})")
    if "next week" in low:
        cues.append(f"next week={(d + datetime.timedelta(days=7)).strftime('%d %B %Y')}")
    if "last month" in low:
        cues.append(f"last month={_shift_month(d, -1)}")
    if "next month" in low:
        cues.append(f"next month={_shift_month(d, 1)}")
    if "last year" in low:
        cues.append(f"last year={d.year - 1}")
    if "next year" in low:
        cues.append(f"next year={d.year + 1}")

    for m_wd in re.finditer(r"\b(last|previous|this|past|on|next)\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", low):
        qual, wd_name = m_wd.group(1), m_wd.group(2)
        twd = WEEKDAYS[wd_name]
        if qual == "next":
            dt_c = d + datetime.timedelta(days=((twd - d.weekday()) % 7 or 7))
        else:
            dt_c = d - datetime.timedelta(days=((d.weekday() - twd) % 7 or 7))
        cues.append(f"{m_wd.group(0)}={dt_c.strftime('%d %B %Y')} (the {wd_name.title()} before {d.strftime('%d %B %Y')})")

    for m_ag in re.finditer(r"\b(\d+|a|one|two|three|four|five|six)\s+(days?|weeks?|months?|years?)\s+(ago|later|from now)\b", low):
        nv = NUM_WORDS.get(m_ag.group(1), int(m_ag.group(1)) if m_ag.group(1).isdigit() else 1)
        u, dr = m_ag.group(2), m_ag.group(3)
        sgn = -1 if dr == "ago" else 1
        if "day" in u:
            res_s = (d + datetime.timedelta(days=sgn * nv)).strftime("%d %B %Y")
        elif "week" in u:
            res_s = (d + datetime.timedelta(days=sgn * 7 * nv)).strftime("%d %B %Y")
        elif "month" in u:
            res_s = _shift_month(d, sgn * nv)
        else:
            res_s = str(d.year + sgn * nv)
        cues.append(f"{m_ag.group(0)}={res_s}")

    if cues:
        dedup = list(dict.fromkeys(cues))[:4]
        return f"{text} [DATE ANCHOR: {'; '.join(dedup)}]"
    return text


MONTH_MAP = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}

def extract_query_date_window(query: str, query_date: str):
    q_low = query.lower()
    d = parse_session_date(query_date) if query_date else None
    if d is not None:
        m = re.search(
            r"\b(?:in the\s+)?(?:past|last|previous|over the past|over the last)\s+(\d+|a|one|two|three|four|five|six|couple of|few)\s+(days?|weeks?|months?|years?)\b",
            q_low,
        )
        if m:
            raw_n, unit = m.group(1), m.group(2)
            ext_map = {**NUM_WORDS, "couple of": 2, "few": 3}
            n = ext_map.get(raw_n, int(raw_n) if raw_n.isdigit() else 1)
            if "day" in unit: return (d - datetime.timedelta(days=n + 1), d)
            if "week" in unit: return (d - datetime.timedelta(days=7 * n + 2), d)
            if "month" in unit: return (d - datetime.timedelta(days=31 * n + 3), d)
            if "year" in unit: return (d - datetime.timedelta(days=366 * n), d)
        if "last week" in q_low or "past week" in q_low or "this past week" in q_low:
            return (d - datetime.timedelta(days=9), d)
        if "last month" in q_low or "past month" in q_low:
            return (d - datetime.timedelta(days=34), d)
        if "yesterday" in q_low:
            return (d - datetime.timedelta(days=2), d)
    m_mon = re.search(r"\b(?:in|during)\s+(january|february|march|april|may|june|july|august|september|october|november|december)(?:\s+(\d{4}))?\b", q_low)
    if m_mon:
        mon = MONTH_MAP[m_mon.group(1)]
        yr = int(m_mon.group(2)) if m_mon.group(2) else (d.year if d else None)
        if yr is not None:
            if d is not None and m_mon.group(2) is None and mon > d.month:
                yr -= 1
            start_d = datetime.date(yr, mon, 1)
            end_d = datetime.date(yr + (1 if mon == 12 else 0), (1 if mon == 12 else mon + 1), 1) - datetime.timedelta(days=1)
            return (start_d, end_d)
    return None
