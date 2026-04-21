"""Remote image/text embedding provider backed by an external CLIP service."""

from __future__ import annotations

import base64
import os
from typing import Any

import cv2
import numpy as np
import requests

from dimos.utils.logging_config import setup_logger

logger = setup_logger()


class RemoteImageEmbeddingProvider:
    """Generate embeddings by calling a separately deployed CLIP HTTP service."""

    def __init__(
        self,
        model_name: str = "clip",
        dimensions: int = 512,
        service_url: str = "http://127.0.0.1:18080",
        timeout_s: float = 15.0,
    ) -> None:
        self.model_name = model_name
        self.dimensions = dimensions
        self.service_url = service_url.rstrip("/")
        self.timeout_s = timeout_s
        logger.info(
            "RemoteImageEmbeddingProvider initialized.",
            model_name=model_name,
            service_url=self.service_url,
            timeout_s=timeout_s,
        )

    def get_embedding(self, image: np.ndarray | str | bytes) -> np.ndarray:
        payload = {
            "model_name": self.model_name,
            "dimensions": self.dimensions,
            "image_base64": self._image_to_base64(image),
        }
        return self._post_embedding("/embed/image", payload)

    def get_text_embedding(self, text: str) -> np.ndarray:
        payload = {
            "model_name": self.model_name,
            "dimensions": self.dimensions,
            "text": text,
        }
        return self._post_embedding("/embed/text", payload)

    def _post_embedding(self, path: str, payload: dict[str, Any]) -> np.ndarray:
        url = f"{self.service_url}{path}"
        response = requests.post(url, json=payload, timeout=self.timeout_s)
        response.raise_for_status()
        body = response.json()
        embedding_raw = body.get("embedding")
        if not isinstance(embedding_raw, list):
            raise ValueError(f"Invalid embedding response from {url}: {body}")

        embedding = np.asarray(embedding_raw, dtype=np.float32)
        if embedding.ndim != 1:
            raise ValueError(f"Expected 1D embedding vector, got shape {embedding.shape}")
        return embedding

    def _image_to_base64(self, image: np.ndarray | str | bytes) -> str:
        if isinstance(image, np.ndarray):
            ok, encoded = cv2.imencode(".jpg", image)
            if not ok:
                raise ValueError("Failed to encode ndarray image as JPEG")
            return base64.b64encode(encoded.tobytes()).decode("utf-8")

        if isinstance(image, bytes):
            return base64.b64encode(image).decode("utf-8")

        if isinstance(image, str):
            if os.path.isfile(image):
                with open(image, "rb") as f:
                    return base64.b64encode(f.read()).decode("utf-8")

            # The string may already be base64 image payload.
            try:
                base64.b64decode(image, validate=True)
                return image
            except Exception as e:
                raise ValueError("String image input must be file path or base64 payload") from e

        raise ValueError(f"Unsupported image type: {type(image)}")

