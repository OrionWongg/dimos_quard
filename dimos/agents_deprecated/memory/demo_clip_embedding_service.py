"""Standalone CLIP embedding HTTP service for running in a separate Python env.

Run this with your GPU-enabled environment, for example:

    python -m dimos.agents_deprecated.memory.demo_clip_embedding_service --host 0.0.0.0 --port 18080
"""

from __future__ import annotations

import argparse
import base64
from typing import Any

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from dimos.agents_deprecated.memory.image_embedding import ImageEmbeddingProvider

app = FastAPI(title="dimos-clip-embedding-service")
_providers: dict[tuple[str, int], ImageEmbeddingProvider] = {}


class ImageEmbeddingRequest(BaseModel):
    model_name: str = "clip"
    dimensions: int = 512
    image_base64: str


class TextEmbeddingRequest(BaseModel):
    model_name: str = "clip"
    dimensions: int = 512
    text: str


def _get_provider(model_name: str, dimensions: int) -> ImageEmbeddingProvider:
    key = (model_name, dimensions)
    if key not in _providers:
        _providers[key] = ImageEmbeddingProvider(model_name=model_name, dimensions=dimensions)
    return _providers[key]


def _decode_base64_image(image_base64: str) -> np.ndarray:
    try:
        image_bytes = base64.b64decode(image_base64)
        buffer = np.frombuffer(image_bytes, dtype=np.uint8)
        image = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("Decoded image is empty")
        return image
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid image payload: {e!s}") from e


@app.get("/healthz")
def healthcheck() -> dict[str, Any]:
    return {"status": "ok"}


@app.post("/embed/image")
def embed_image(req: ImageEmbeddingRequest) -> dict[str, Any]:
    provider = _get_provider(req.model_name, req.dimensions)
    image = _decode_base64_image(req.image_base64)
    embedding = provider.get_embedding(image)
    return {"embedding": embedding.astype(np.float32).tolist()}


@app.post("/embed/text")
def embed_text(req: TextEmbeddingRequest) -> dict[str, Any]:
    provider = _get_provider(req.model_name, req.dimensions)
    embedding = provider.get_text_embedding(req.text)
    return {"embedding": embedding.astype(np.float32).tolist()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Start standalone CLIP embedding service.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=18080, type=int)
    args = parser.parse_args()

    try:
        import uvicorn
    except ImportError as e:
        raise RuntimeError(
            "uvicorn is required to run demo_clip_embedding_service. Install with `pip install uvicorn`."
        ) from e

    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()

