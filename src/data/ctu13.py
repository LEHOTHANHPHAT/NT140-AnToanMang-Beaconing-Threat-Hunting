"""CTU-13 real-data adapter entrypoint.

Delegates to :func:`src.data.prepare_ctu13.convert` so callers importing
``src.data.ctu13.prepare_ctu13`` get the full SQLite-staged CTU-13 pipeline
supporting both TCP and UDP as well as ``total_packets`` and ``durations``.
"""

import json
import tempfile
from pathlib import Path

from src.data.prepare_ctu13 import convert


def prepare_ctu13(
    input_path,
    dataset_id="ctu13",
    output_dir=None,
    protocols=("tcp", "udp"),
    min_events=5,
    source_url=None,
):
    """Convert a CTU-13 ``.binetflow`` capture into schema 1.1 flow payload.

    When ``output_dir`` is provided, ``flows.json``, ``labels.json``, and
    ``summary.json`` are written there and the summary dict is returned.
    When ``output_dir`` is ``None``, conversion runs in a temporary directory
    and the parsed ``flows.json`` payload (without labels) is returned.
    """
    if output_dir is not None:
        return convert(
            input_path=input_path,
            output_dir=Path(output_dir),
            dataset_id=dataset_id,
            protocols=protocols,
            min_events=min_events,
            source_url=source_url,
        )

    with tempfile.TemporaryDirectory(prefix="ctu13-mem-") as tmp:
        out = Path(tmp)
        convert(
            input_path=input_path,
            output_dir=out,
            dataset_id=dataset_id,
            protocols=protocols,
            min_events=min_events,
            source_url=source_url,
        )
        return json.loads((out / "flows.json").read_text(encoding="utf-8"))
