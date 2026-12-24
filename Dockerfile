FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY examples ./examples
RUN pip install --no-cache-dir .
RUN useradd --system --no-create-home oam
USER oam
ENTRYPOINT ["oam"]
CMD ["serve", "--host", "0.0.0.0"]
