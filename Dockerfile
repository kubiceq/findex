FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends cron \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p data

COPY crontab.txt /etc/cron.d/findex
RUN chmod 0644 /etc/cron.d/findex && crontab /etc/cron.d/findex

EXPOSE 5000

CMD cron; python fetcher.py; exec python app.py
