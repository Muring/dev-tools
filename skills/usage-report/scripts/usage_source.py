"""Bounded stable JSONL reads. Source bytes are never repaired or written."""
import hashlib
import json
import math
import os
from pathlib import Path
import time
import uuid


def identity(stat):
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def read_attempt(path):
    with path.open('rb') as stream:
        before = identity(os.fstat(stream.fileno()))
        raw = stream.read()
        after = identity(os.fstat(stream.fileno()))
    return raw, before, after


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def auxiliary_fragment(raw, tool, sessions):
    """Recognize one narrowly bounded diagnostic shape, never recovered usage.

    A missing *outer* closing brace is accepted only after parsing the entire
    candidate and validating its closed scalar schema and known session. The
    object is used for classification only and is never yielded as a record.
    """
    if tool != 'Claude' or len(raw) > 4096 or b'\0' in raw:
        return False
    fields = {'type', 'sessionId', 'totalCostUSD', 'totalAPIDuration',
              'totalAPIDurationWithoutRetries', 'totalToolDuration',
              'totalLinesAdded', 'totalLinesRemoved', 'totalDuration', 'startTime'}
    try:
        obj = json.loads(raw.decode('utf-8') + '}', object_pairs_hook=unique_object)
        if not isinstance(obj, dict) or set(obj) != fields or obj['type'] != 'cost-state':
            return False
        if not isinstance(obj['sessionId'], str) or str(uuid.UUID(obj['sessionId'])) != obj['sessionId']:
            return False
        if obj['sessionId'] not in sessions:
            return False
        # The observed writer ends this diagnostic with its millisecond start
        # time. Reject shorter numeric prefixes rather than guessing a value.
        if list(obj)[-1] != 'startTime' or type(obj['startTime']) is not int or not 10**12 <= obj['startTime'] < 10**13:
            return False
        cost = obj['totalCostUSD']
        if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
            return False
        return all(type(obj[k]) is int and obj[k] >= 0 for k in fields - {'type', 'sessionId', 'totalCostUSD'})
    except (ValueError, UnicodeError, TypeError, OverflowError, AttributeError):
        return False


def parse(raw, path, tool):
    rows, failures, notes, sessions = [], [], [], set()
    # JSONL line numbers are LF-delimited, including approved gap locations.
    lines = raw.split(b'\n')
    if not lines[-1]:
        lines.pop()
    for number, line in enumerate(lines, 1):
        try:
            obj = json.loads(line.decode('utf-8'))
            if not isinstance(obj, dict):
                raise ValueError('JSONL record must be an object')
            rows.append((number, obj))
            sid = obj.get('sessionId')
            # Only complete Claude records establish this file's session.
            if tool == 'Claude' and obj.get('type') in ('assistant', 'user') and isinstance(sid, str):
                sessions.add(sid)
        except (ValueError, UnicodeError):
            failures.append((number, line))
    warnings = []
    for number, line in failures:
        content = line.removesuffix(b'\n').removesuffix(b'\r')
        if len(sessions) == 1 and auxiliary_fragment(content, tool, sessions):
            notes.append(dict(code='source_auxiliary_truncated', line=number,
                              bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
                              record_type='cost-state', classifier='closed-scalar-schema-v1'))
        else:
            # Preserve the exact approved-NUL warning contract.
            warnings.append(f'{path}:{number}: unreadable JSON record (possibly active write)')
    pending = bool(failures and failures[-1][0] == len(lines) and not raw.endswith(b'\n'))
    return rows, warnings, notes, pending


def read_source(path, tool=None, attempts=3, delay=0.05):
    path = Path(path)
    for attempt in range(attempts):
        try:
            raw, before, after = read_attempt(path)
            current = identity(path.stat())
            if before != after or after != current or len(raw) != after[2]:
                raise OSError('Source changed while reading')
            rows, warnings, notes, pending = parse(raw, path, tool)
            if pending and attempt + 1 < attempts:
                time.sleep(delay)
                continue
            if identity(path.stat()) != after:
                raise OSError('Source changed while parsing')
            return dict(rows=rows, warnings=warnings, notes=notes, identity=after,
                        fingerprint=[after[2], after[3]], pending_tail=pending)
        except OSError:
            if attempt + 1 < attempts:
                time.sleep(delay)
    return dict(rows=[], warnings=[f'{path}: source changed or unavailable after bounded retries'],
                notes=[], identity=None, fingerprint=None, pending_tail=False)
