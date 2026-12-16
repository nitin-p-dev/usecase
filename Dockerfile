FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY sandbox/ ./sandbox/
COPY backend/ ./backend/
COPY docs-and-runbooks/ ./docs-and-runbooks/
COPY start_all.py ./start_all.py
COPY run_cloud.py ./run_cloud.py
RUN mkdir -p logs && python docs-and-runbooks/generate_assets.py

EXPOSE 8000

CMD ["python", "run_cloud.py"]
