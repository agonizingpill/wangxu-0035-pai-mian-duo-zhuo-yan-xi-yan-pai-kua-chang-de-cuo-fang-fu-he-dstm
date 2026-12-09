"""Estimate hall labels from historical announcement text using Complement Naive Bayes.

The historical corpus is routinely lopsided: late records may add hundreds of
announcements for one hall while the other keeps only its original handful.
Text statistics must therefore be computed per class, never per document count,
so that a hall's label does not drift merely because it received more records.

Concretely:

* the TF-IDF vocabulary is fitted without corpus-level idf, then each feature
  gets an idf derived from the *mean within-class document frequency*.  A term
  seen in half of one hall's notes and half of the other hall's notes is
  "common" no matter how many notes each hall happens to have.
* every class contributes the same total sample weight to ComplementNB, so the
  class prior and the complement counts are those of one average class.

The routine is pure (takes the evidence rows and the query text) so the same
basis can be replayed from a stored batch.
"""
from collections import Counter
from hashlib import sha256
import json

import numpy as np
import scipy.sparse as sp
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.naive_bayes import ComplementNB
from sklearn.preprocessing import normalize

from core.errors import DomainError

MIN_SAMPLES_PER_HALL = 3
CONFIDENCE_FLOOR = 0.58


def sample_counts(rows):
    return dict(Counter(row["hall"] for row in rows))


def basis_digest(rows):
    canonical = [
        {"reference": str(row["reference"]), "hall": str(row["hall"]),
         "dispatch_text": str(row["dispatch_text"])}
        for row in sorted(rows, key=lambda row: (str(row["reference"]), str(row["hall"])))
    ]
    return sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _balanced_idf(documents, labels, class_count):
    """idf from the mean per-class document frequency, independent of class size."""
    present = (documents > 0).astype(np.float64)
    frequencies = [
        np.asarray(present[labels == label].mean(axis=0)).ravel()
        for label in range(class_count)
    ]
    balanced_df = np.mean(frequencies, axis=0)
    # The usual smoothed idf, but with the balanced prevalence instead of the
    # corpus-wide prevalence; the +1 keeps unseen terms neutral.
    return np.log((class_count + 1) / (balanced_df + 1)) + 1


def classify(rows, text):
    counts = sample_counts(rows)
    if len(counts) < 2 or min(counts.values()) < MIN_SAMPLES_PER_HALL:
        raise DomainError(409, "Hall screening requires at least three sample announcements per hall")
    labels_in_rows = sorted(counts)

    labels = np.array([labels_in_rows.index(str(row["hall"])) for row in rows], dtype=np.int64)
    vectorizer = TfidfVectorizer(analyzer="char", ngram_range=(2, 4), sublinear_tf=True, use_idf=False)
    documents = vectorizer.fit_transform([row["dispatch_text"] for row in rows])
    query = vectorizer.transform([text])

    weights = sp.diags(_balanced_idf(documents, labels, len(labels_in_rows)))
    documents = normalize(documents @ weights)
    query = normalize(query @ weights)

    sample_weight = np.array([1.0 / counts[str(row["hall"])] for row in rows], dtype=np.float64)
    estimator = ComplementNB(alpha=0.65).fit(documents, labels, sample_weight=sample_weight)
    probabilities = estimator.predict_proba(query)[0]
    ranking = sorted(
        [
            {"hall": labels_in_rows[label], "score": round(float(probability), 6)}
            for label, probability in zip(estimator.classes_, probabilities, strict=True)
        ],
        key=lambda item: (-item["score"], item["hall"]),
    )
    return {
        "method": "balanced_complement_naive_bayes",
        "candidate_halls": ranking,
        "top_suggestion": ranking[0]["hall"] if query.nnz and ranking[0]["score"] >= CONFIDENCE_FLOOR else None,
        "training_sha256": basis_digest(rows),
        "samples_per_hall": {hall: int(counts[hall]) for hall in labels_in_rows},
    }
