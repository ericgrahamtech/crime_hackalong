import requests
import json
import os
import time

BASE_URL = "https://www.justice.gov/api/v1/press_releases.json"
TITLE_KEYWORDS = [
    "human trafficking",
    "sex trafficking",
    "labor trafficking",
    "forced labor",
    "involuntary servitude",
    "sex trafficking of a minor",
    "commercial sex",
    "peonage"  # rare but legally relevant
]
BODY_KEYWORDS = [
    "migrant", "minor exploitation", "child exploitation", "prostitution",
    "smuggling", "coercion", "fraud", "debt bondage", "slavery"
]
OUTPUT_FILE = "data/raw_press_releases.json"
FIELDS = "uuid,title,date,body,component,topic,url"

def fetch_keyword(keyword, max_pages=20):
    """Fetches all press releases matching a keyword via server-side title filter."""
    results = []
    page = 0
    while page < max_pages:
        params = {
            "parameters[title]": keyword,
            "fields": FIELDS,
            "pagesize": 50,
            "page": page,
            "sort": "created",
            "direction": "DESC",
        }
        try:
            response = requests.get(BASE_URL, params=params, timeout=15)
            response.raise_for_status()
            data = response.json()
        except Exception as e:
            print(f"Error on '{keyword}' page {page}: {e}")
            break

        items = data.get("results", [])
        if not items:
            break
        results.extend(items)

        count = int(data.get("metadata", {}).get("resultset", {}).get("count", 0))
        print(f"'{keyword}' page {page}: {len(items)} items (total available: {count})")

        page += 1
        if page * 50 >= count:
            break
        time.sleep(0.3)

    return results

def filter_by_body(items):
    """Filter items by BODY_KEYWORDS in title+body content."""
    filtered = []
    for item in items:
        title = (item.get("title") or "").lower()
        body  = (item.get("body") or "").lower()
        content = title + " " + body

        if any(word.lower() in content for word in BODY_KEYWORDS):
            filtered.append(item)
    return filtered

def fetch_all():
    all_results = []
    for kw in TITLE_KEYWORDS:
        keyword_results = fetch_keyword(kw)
        keyword_filtered = filter_by_body(keyword_results)
        all_results.extend(keyword_filtered)

    unique_results = {res["uuid"]: res for res in all_results}.values()
    print(f"Total unique relevant press releases found (after body filter): {len(unique_results)}")
    return list(unique_results)
def save_to_file(data):
    os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    print(f"Successfully saved {len(data)} records to {OUTPUT_FILE}")

if __name__ == "__main__":
    results = fetch_all()
    if results:
        save_to_file(results)
    else:
        print("No relevant data found or error occurred.")