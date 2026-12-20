FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# Меньше «запасов» памяти у системного распределителя: на Railway платишь за каждый занятый МБ
ENV MALLOC_ARENA_MAX=2

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY config ./config

# База найденных клиентов. Подключи сюда постоянный диск (Volume на Railway, -v в docker run),
# иначе после каждого обновления бот забудет, какие сайты уже проверял.
ENV DB_PATH=/app/data/leads.db

CMD ["python", "bot.py"]
