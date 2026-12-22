# Powerwall night charge

Sets the Tesla Powerwall backup reserve to **100% at 23:30** and **5% at 05:28** (UK time), every day, using GitHub Actions and Tesla's official Fleet API.

- Schedule and settings: `scripts/powerwall.py` (top of file)
- Run it by hand: Actions → *Powerwall night charge* → Run workflow
- Tesla login is stored encrypted in `state/token.enc`
