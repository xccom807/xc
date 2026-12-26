# Current repair-copy figures

The editable Mermaid sources and PNG previews are generated from `schema_v3/0001.sql` and the current `TaskEscrow.sol` by `scripts/build_review_figures.py`. The schema source reports 22 tables and 175 fields. The core/support previews show primary and foreign-key relationships; the Mermaid ER source lists every column and relationship. The architecture and escrow-state figures describe the current source and are not evidence of deployment or end-to-end execution.

Regenerate from this project copy with `python scripts/build_review_figures.py` (requires Pillow for PNG output).
