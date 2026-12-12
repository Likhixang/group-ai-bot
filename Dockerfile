FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    iputils-ping dnsutils nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py ipcheck.py ipqry_score.cjs ipqry_web_score.cjs ./
COPY fonts/ ./fonts/

CMD ["python", "bot.py"]
