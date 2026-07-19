import json, re
import pandas as pd

with open("data/raw_press_releases.json", "r", encoding="utf-8") as f:
    raw = json.load(f)

def clean_html(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()

rows = []
for item in raw:
    rows.append({
        "uuid": item.get("uuid"),
        "title": item.get("title"),
        "date": pd.to_datetime(float(item.get("date")), unit="s"),
        "text": clean_html(item.get("body")),
        "component": (item.get("component") or [{}])[0].get("name"),
        "topic": ", ".join(t.get("name", "") for t in (item.get("topic") or [])),
        "url": item.get("url"),
    })

df = pd.DataFrame(rows).sort_values("date")
df.to_parquet("data/doj_press_chunks.parquet", index=False)