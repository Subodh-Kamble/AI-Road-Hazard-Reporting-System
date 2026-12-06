# Road Hazard ML Pipeline (`ml/`)

Separate Python 3.12.12 environment for dataset acquisition, auditing, conversion, evaluation, and training. Kept isolated from `backend/.venv`.

## Environment Setup (Windows PowerShell)

```powershell
Set-Location "e:\BE PROJECT"
uv venv --python 3.12.12 ml\.venv
uv pip install --python ml\.venv\Scripts\python.exe -r ml\requirements.txt
```

## Required Credentials (Local Only, Never Committed)

- **Kaggle**: Place your token at `~/.kaggle/kaggle.json` (`%USERPROFILE%\.kaggle\kaggle.json`).
- **Roboflow**: Set `ROBOFLOW_API_KEY` in your user/session environment.

## Scripts (Task A01)

1. `python ml/scripts/fetch_rdd2022_india.py` — Streams `RDD2022/India.zip` (~502 MB) via HTTP Range from official Figshare DOI `10.6084/m9.figshare.21431547`.
2. `python ml/scripts/fetch_kaggle.py` — Downloads approved Kaggle datasets (`bharatpothole`, etc.).
3. `python ml/scripts/fetch_roboflow.py` — Exports verified Roboflow Universe projects in YOLOv8 format.
4. `python ml/scripts/fetch_huggingface.py` — Downloads approved Hugging Face subsets (`EPDCL/pd-defect` `pole_lean_assessment/object_detection`).
5. `python ml/scripts/convert_voc_to_yolo.py` — Converts VOC XML, YOLO bbox, and YOLO polygon labels into unified YOLO format under `ml/data/interim/` with per-image source metadata.
6. `python ml/scripts/audit_dataset.py` — Computes per-source/per-class counts, corrupt files, invalid/degenerate boxes, within/cross-source SHA-256 & pHash duplicates, resolution/blur/night stats, and renders 20 sample images per class into `ml/reports/samples/`.

## Tests

```powershell
Set-Location "e:\BE PROJECT\ml"
.\.venv\Scripts\pytest.exe -v
```
