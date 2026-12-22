# Hasil eksperimen P08 v10 exp1 (GPU lokal, run 20261215-195257)

Lokasi tetap artefak final run `20261215-195257`, dibuat otomatis oleh `training/train_final.py`.
Semua isi adalah **salinan**; sumber tetap di `training/runs/final/20261215-195257/`.
Cek hash: `Get-FileHash` di PowerShell atau `sha256sum -c SHA256SUMS.txt`.

- Dataset: v10 (`data/dataset-final.zip`, SHA-256 `6b7e08ef3495bfcfd02c70579a6fbbbf2bcbba2ec76d9a575ccd45da1d818ac0`), train 1775 / valid 357 / test 251.
- Bobot awal: PeterHdd `models/pretrained/best.pt` (sama dengan v10), SHA-256 `af2ac6ce7bfec72e71643659ac946caf80ced84869e526a60135c457abfbb200`.
- `best.pt` exp1: SHA-256 `65840707b15ea6c9d0a1c1d4bda3cb2de01f8a22e42b17b3b3da2d78f091beae`.
- Parameter exp1: {"epochs": 60, "patience": 15, "cos_lr": true, "close_mosaic": 15, "mixup": 0.15, "scale": 0.7, "imgsz": 640, "batch": 8, "workers": 2, "seed": 42}
- Parameter v10 (pembanding): {"epochs": 30, "patience": 8, "cos_lr": false, "close_mosaic": 10, "mixup": 0.0, "scale": 0.5}, imgsz 640, batch 8, seed 42.

## Validasi (357 gambar; dievaluasi ulang di run ini dengan pengaturan sama)

| Model | Precision | Recall | mAP50 | mAP50-95 |
|---|---:|---:|---:|---:|
| v10 (`_arsip/weights/p08-v10-local-20261215/best.pt`) | 0.677 | 0.572 | 0.572 | 0.335 |
| exp1 (`best.pt`) | 0.677 | 0.589 | 0.594 | 0.358 |

Keputusan (aturan: exp1 jika delta mAP50-95 >= 0.01 dan delta mAP50 >= -0.01): **exp1**
(delta mAP50-95 0.0225, delta mAP50 0.0215).

Satu seed saja; selisih di bawah 0,01 dianggap sama. Data **test belum dibuka**; angka ini bukan performa akhir.


## Ekspor ONNX (2026-12-15)

`best.onnx` SHA-256 `e4e658f3f1b29a197943ce8811b5beadcc05c85083826b7423ec03242fc9a9bf` (lihat `best.onnx.sha256`), diekspor dari `best.pt` ini dengan ultralytics 8.4.7: opset 22, imgsz 640, batch 1, statis, FP32, tanpa NMS. Input `images` [1,3,640,640] RGB 0-1 letterbox, output `output0` [1,5,8400]; sama dengan format `models/pretrained/best.onnx` yang dipakai `app/pilot_onnx.py`. Uji konsistensi vs PyTorch pada 20 gambar validasi: `onnx-check.json`. Belum diintegrasikan ke aplikasi.


## Evaluasi TEST satu kali (2026-12-15T20:41:41+07:00)

Dijalankan sekali oleh `training/evaluate_test.py` (bersegel `test-eval.lock`; detail di `test-eval.json`).
Bobot `best.pt` SHA-256 `65840707b15ea6c9d0a1c1d4bda3cb2de01f8a22e42b17b3b3da2d78f091beae` (dicek sebelum dan sesudah). 251 gambar test, 370 objek.
Pengaturan sama dengan validasi: imgsz 640, conf 0.001, iou 0.6, batch 8.

| Split | Precision | Recall | mAP50 | mAP50-95 |
|---|---:|---:|---:|---:|
| valid (357) | 0.677 | 0.589 | 0.594 | 0.358 |
| **test (251)** | **0.731** | **0.441** | **0.492** | **0.286** |

Angka test ini final untuk exp1 dan tidak boleh dipakai untuk memilih model atau ambang lagi.
