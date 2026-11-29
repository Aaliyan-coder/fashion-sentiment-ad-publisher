"""Multilingual transformer sentiment model (default: cardiffnlp/twitter-xlm-roberta-base-sentiment).
Runs batched on GPU if available (fp16), CPU otherwise."""
from __future__ import annotations

import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

LABELS = ["negative", "neutral", "positive"]


@dataclass
class Prediction:
    label: str
    score: float         # polarity mapped to 0..1: (p_pos - p_neg + 1) / 2
    confidence: float    # probability of the predicted label
    prob_negative: float
    prob_neutral: float
    prob_positive: float


def label_indices(config) -> dict[str, int]:
    """label name -> output index, from a transformers model config."""
    id2label = {int(k): str(v).lower() for k, v in config.id2label.items()}
    if set(id2label.values()) >= set(LABELS):
        return {lab: i for i, lab in id2label.items()}
    # Generic LABEL_0..2 names: cardiffnlp order is negative, neutral, positive.
    return {lab: i for i, lab in enumerate(LABELS)}


class SentimentModel:
    def __init__(self, model_name: str, batch_size: int = 32, max_length: int = 128, device: str | None = None,
                 model=None, tokenizer=None):
        """Loads `model_name`, or wraps an already-loaded model/tokenizer (used during fine-tuning)."""
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self.torch = torch
        self.model_name = model_name
        self.batch_size = batch_size
        self.max_length = max_length
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        if model is None:
            log.info("Loading sentiment model %s on %s", model_name, self.device)
            tokenizer = AutoTokenizer.from_pretrained(model_name)
            model = AutoModelForSequenceClassification.from_pretrained(model_name)
            if self.device == "cuda":
                model = model.half()
            model.to(self.device).eval()
        self.tokenizer = tokenizer
        self.model = model
        self.index_of = label_indices(model.config)

    def predict(self, texts: list[str]) -> list[Prediction]:
        torch = self.torch
        results: list[Prediction | None] = [None] * len(texts)
        # sort by length so each batch pads to a similar size (much faster on CPU)
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        for start in range(0, len(order), self.batch_size):
            idx = order[start:start + self.batch_size]
            batch = [texts[i] or "." for i in idx]
            enc = self.tokenizer(batch, padding=True, truncation=True, max_length=self.max_length,
                                 return_tensors="pt").to(self.device)
            with torch.inference_mode():
                probs = torch.softmax(self.model(**enc).logits.float(), dim=-1).cpu().numpy()
            for i, p in zip(idx, probs):
                pn, pu, pp = (float(p[self.index_of[lab]]) for lab in LABELS)
                trio = {"negative": pn, "neutral": pu, "positive": pp}
                label = max(trio, key=trio.get)
                results[i] = Prediction(label, round((pp - pn + 1) / 2, 4), round(trio[label], 4),
                                        round(pn, 4), round(pu, 4), round(pp, 4))
        return results  # type: ignore[return-value]
