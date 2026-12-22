# ARAM: Mayhem Overlay

Personal, local ARAM: Mayhem (`queueId: 2400`) augment tier and synergy reference tool.

## Setup

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Paste your own Riot Personal/Development API key into `.env` (`RIOT_API_KEY=...`). Never commit `.env`.

## Notes

- Uses only official Riot APIs (`account-v1`, `match-v5`, Data Dragon) and local Live Client Data (`127.0.0.1:2999`) / screen OCR.
- No memory reading, DLL injection, gameplay automation, or raw augment win-rate display.
- Not endorsed by Riot Games and does not reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties.
