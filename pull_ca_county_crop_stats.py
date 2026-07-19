"""
pull_ca_county_crop_stats.py

One-time (per year) batch job: computes a crop-composition summary for every
California county from the USDA Cropland Data Layer, via
cropland_utils.compute_county_crop_summary.

Looping live over all 58 CA counties against USDA's free CropScape service
takes roughly a minute or two and isn't something leaflet_ca_map.py should
do on every page load, so this script runs it once and caches the result to
data/ca_county_crop_stats_{year}.csv. The app reads that CSV directly; rerun
this script (or use the app's "recompute now" fallback) if you want a
different year or the cache is missing.

Usage:
    python pull_ca_county_crop_stats.py [--year 2022] [--out-dir data]

NOTE for anyone reading the output CSV: the `fips` column is written as a
zero-padded string ("06019"), but plain `pd.read_csv(...)` will silently
infer it as an integer and drop the leading zero. Always read it back with
`pd.read_csv(path, dtype={"fips": str})` -- leaflet_ca_map.py does this.
"""

import argparse

import cropland_utils as cdl


def main(year: int, out_dir: str = "data") -> None:
    errors = []

    def progress(i, total, name, error):
        if i == 1:
            print(f"Pulling CDL stats for {total} California counties, year {year}...")
        status = f"FAILED: {error}" if error else "ok"
        print(f"[{i}/{total}] {name}: {status}")
        if error:
            errors.append((name, error))

    df = cdl.build_ca_county_crop_stats(year, progress_callback=progress)

    if df.empty:
        raise SystemExit("No counties succeeded -- aborting without writing a file.")

    out_path = f"{out_dir}/ca_county_crop_stats_{year}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved {len(df)} counties to {out_path}")

    if errors:
        print(f"\n{len(errors)} counties failed and were skipped (rerun the script to retry them):")
        for name, msg in errors:
            print(f"  {name}: {msg}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, default=2022, help="CDL year to pull (default: 2022)")
    parser.add_argument("--out-dir", default="data", help="Output directory (default: data)")
    args = parser.parse_args()
    main(args.year, args.out_dir)
