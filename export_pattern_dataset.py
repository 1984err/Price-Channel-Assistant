from pathlib import Path

from journal import passive_event_dataset


def run() -> Path:
    output_dir = Path("data") / "exports"
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "channel_pattern_dataset.csv"
    passive_event_dataset(limit=1_000_000).to_csv(output, index=False)
    print(f"Pattern dataset written to {output.resolve()}")
    return output


if __name__ == "__main__":
    run()
