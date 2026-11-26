FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && mkdir /reports && chown 65532:65532 /reports
USER 65532:65532
WORKDIR /reports
ENTRYPOINT ["endpointguard"]
CMD ["--help"]
