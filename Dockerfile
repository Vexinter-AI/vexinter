FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml ./
COPY vexinter ./vexinter
COPY sql ./sql
COPY services ./services
COPY examples ./examples
RUN pip install --no-cache-dir ".[server]"
EXPOSE 8000
CMD ["uvicorn", "services.app:app", "--host", "0.0.0.0", "--port", "8000"]