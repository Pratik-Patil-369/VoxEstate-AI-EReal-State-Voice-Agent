FROM python:3.11-slim
WORKDIR /app
COPY apps/agent/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY apps/agent ./apps/agent
ENV PYTHONPATH=/app
CMD ["python", "apps/agent/agent.py", "start"]
