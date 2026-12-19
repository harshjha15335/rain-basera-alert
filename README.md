# Rain Basera Alert: Cold-Night Shelter Tripwire

[![ci](https://github.com/harshjha15335/rain-basera-alert/actions/workflows/ci.yml/badge.svg)](https://github.com/harshjha15335/rain-basera-alert/actions/workflows/ci.yml)

Built for WeMakeDevs × AWS Winter Hacks. Serverless on AWS SAM in `ap-south-1` (Mumbai).

On a Delhi cold-wave night, when every night-shelter (rain basera) bed in a zone is full, Rain Basera
Alert dispatches a volunteer over Telegram with a Hindi voice brief, and escalates to the next
volunteer if nobody answers.

**Code decides, AI words.** Whether to alert is decided only by `src/rb_shared/imd_rule.py` (IMD
cold-wave thresholds) and `src/rb_shared/tripwire.py` (zone bed check). Amazon Bedrock only writes
the wording, and a fixed Hindi template replaces it whenever Bedrock fails.

## Data honesty

| Data | Label | Source |
| --- | --- | --- |
| Tonight's Delhi minimum temperature | `LIVE` | Open-Meteo forecast API |
| Climatological normal minimum | `DERIVED` | ERA5 1991–2020 via the Open-Meteo archive, ±7-day window mean |
| Shelter bed counts, volunteer acks | `SIMULATED` | Seeded demo data |

The cold-wave level is a single-point approximation of the IMD criteria, **not** an official IMD
declaration.

## Deploy

See [`docs/DEPLOY.md`](docs/DEPLOY.md): PowerShell 5.1 commands one per line, the manual console
checks, the demo run and teardown. Where the build departs from the design doc
([`docs/blueprint.md`](docs/blueprint.md)), the reason is in [`docs/decisions.md`](docs/decisions.md).

## Development

```bash
pip install -r requirements-dev.txt
ruff check .
python -m pytest -q
```

## License

MIT, see [LICENSE](LICENSE).
