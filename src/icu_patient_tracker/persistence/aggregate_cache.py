"""Process-local read cache for complete patient aggregates.

Loading one patient aggregate hydrates every hospital day, problem, task, SOAP
document, and rounds record. The presentation layer reads the selected patient many
times per navigation, so repeated loads dominated patient-switch latency.

Safety rules:

* Entries are stored as pickled bytes. Every hit returns a fresh, independent object,
  so a service that mutates a loaded aggregate (and then fails or rolls back) can never
  corrupt the cached copy.
* Any committed ORM write anywhere in the database bumps the generation and drops
  every entry. A writing commit is bracketed by ``begin_write``/``end_write``; while
  any commit is in flight the cache is bypassed entirely, so a hit can never be older
  than what a fresh database read would return at that moment.
* A load that overlaps a commit is never stored: the generation observed before the
  database read must still be current (with no commit in flight) when it is stored.
* Sessions that have already flushed their own writes bypass the cache, so a unit of
  work always reads its own uncommitted changes from the database.
"""

from __future__ import annotations

import pickle
import threading
from collections import OrderedDict
from uuid import UUID

from icu_patient_tracker.domain.patient import Patient

# Session.info flag set once a session has flushed writes in its current transaction.
WROTE_KEY = "aggregate_cache_wrote"
# Session.info flag set while that session holds a ``begin_write`` bracket.
WRITING_KEY = "aggregate_cache_writing"


class AggregateCache:
    """Bounded, generation-checked cache of immutable patient snapshots."""

    def __init__(self, max_entries: int = 64) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be positive.")
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._generation = 0
        self._writers = 0
        self._entries: OrderedDict[UUID, tuple[int, bytes]] = OrderedDict()

    @property
    def generation(self) -> int | None:
        """Return the token a loader must present to ``put``; None while a commit runs."""
        with self._lock:
            return None if self._writers else self._generation

    def invalidate(self) -> None:
        """Drop every snapshot after a committed write or database replacement."""
        with self._lock:
            self._generation += 1
            self._entries.clear()

    def begin_write(self) -> None:
        """Mark a writing commit as in flight and drop every snapshot."""
        with self._lock:
            self._writers += 1
            self._generation += 1
            self._entries.clear()

    def end_write(self) -> None:
        """Finish a writing commit (successful or rolled back)."""
        with self._lock:
            self._writers = max(0, self._writers - 1)
            self._generation += 1
            self._entries.clear()

    def get(self, patient_id: UUID) -> Patient | None:
        with self._lock:
            if self._writers:
                return None
            entry = self._entries.get(patient_id)
            if entry is None or entry[0] != self._generation:
                return None
            self._entries.move_to_end(patient_id)
            payload = entry[1]
        restored = pickle.loads(payload)  # bytes produced by this process only
        return restored if isinstance(restored, Patient) else None

    def put(self, patient: Patient, generation: int | None) -> None:
        """Store a snapshot only if no commit happened since ``generation`` was read."""
        if generation is None:
            return
        try:
            payload = pickle.dumps(patient, protocol=pickle.HIGHEST_PROTOCOL)
        except (pickle.PicklingError, TypeError, AttributeError):
            return
        with self._lock:
            if self._writers or generation != self._generation:
                return
            self._entries[patient.id] = (generation, payload)
            self._entries.move_to_end(patient.id)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
