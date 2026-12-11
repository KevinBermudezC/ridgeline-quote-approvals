import os

from .service import OUTPUT, run_batch


def main() -> None:
    results = run_batch(stock_api_url=os.getenv("STOCK_API_URL"))
    duplicates = sum(row["status"] == "duplicate" for row in results)
    reviews = sum(bool(row["specialist_review_flags"]) for row in results)
    print(
        f"Processed {len(results)} drafts ({reviews} requiring review, {duplicates} duplicate)."
    )
    print(f"Wrote {OUTPUT}")


if __name__ == "__main__":
    main()
