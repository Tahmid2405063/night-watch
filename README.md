# Night Watch

## Setup and run

Requires Python 3.10 or newer. No third-party packages are required.

```sh
python main.py
```

The service listens on port `8000` by default. Set `PORT` to use another port. `GET /health` reports service health; `POST /decide` accepts an event JSON request.

## Tech stack

- Python 3.10+
- Python standard library (`http.server`, threading, JSON)
- Docker (`python:3.12-slim`)

## AI models and tools

- Runtime AI model: none; decisions use the supplied rules and event data.
- AI coding assistants: OpenAI ChatGPT and GitHub Copilot.

## Credits

- Problem statement and rule-language specification: ByteCity AI Hackathon, RUET CSE Fest 2K27.
- Runtime dependencies: Python standard library; no third-party packages.
