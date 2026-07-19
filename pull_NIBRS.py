# Pull_Data.py
import os
import requests
import pandas as pd

# BJS NIBRS National Estimates dataset IDs
ENDPOINTS = {
    # Incident-level aggregates
    "violent_incidents": "r32q-bdaw",
    "property_incidents": "iv7i-eah6",

    # Offense-level aggregates (includes human trafficking sex/labor)
    "violent_offenses": "x3sz-eb6y",
    "property_offenses": "kj7p-vx4s",

    # Victimization counts & rates
    "victimization_counts": "ms42-n765",
    "victimization_rates": "uy37-xgmh",
}

BASE_URL = "https://api.ojp.gov/bjsdataset/v1"
OUTPUT_DIR = "data"


def fetch_bjs_dataset(dataset_id: str) -> pd.DataFrame:
    """Fetch a BJS NIBRS dataset by ID and return as a DataFrame."""
    url = f"{BASE_URL}/{dataset_id}.json"
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    data = r.json()
    return pd.DataFrame(data)


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    for name, dataset_id in ENDPOINTS.items():
        print(f"Fetching {name} ({dataset_id})...")
        df = fetch_bjs_dataset(dataset_id)
        out_path = os.path.join(OUTPUT_DIR, f"nibrs_{name}.csv")
        df.to_csv(out_path, index=False)
        print(f"Saved {df.shape[0]} rows, {df.shape[1]} columns to {out_path}")

    # Example: extract human trafficking sex/labor offenses from violent_offenses
    violent_offenses_path = os.path.join(OUTPUT_DIR, "nibrs_violent_offenses.csv")
    vo = pd.read_csv(violent_offenses_path)

    trafficking = vo[
        vo["indicator_name"].str.contains("Human Trafficking", case=False, na=False)
    ]
    trafficking_out = os.path.join(OUTPUT_DIR, "nibrs_human_trafficking_offenses.csv")
    trafficking.to_csv(trafficking_out, index=False)
    print(f"Saved {len(trafficking)} trafficking rows to {trafficking_out}")


if __name__ == "__main__":
    main()