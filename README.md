# Beaconing Threat Hunting (NT140 — An toàn mạng)

Đồ án nhóm 2 thành viên (**Thành Phát** & **Huy Phát**) về phát hiện dấu hiệu **beaconing** không giám sát từ log mạng, tham chiếu bài báo **Mahboubi et al., *Lurking in the shadows: Unsupervised decoding of beaconing communication for enhanced cyber threat hunting* (JNCA 2025, DOI: `10.1016/j.jnca.2025.104127`)**, kèm các nâng cấp hiện đại về toán học, phân tích phổ và đánh giá.

> **Lưu ý nguyên tắc:** Điểm số trong hệ thống dùng để **xếp hạng nhóm nghi vấn phục vụ threat hunting**, không tự khẳng định tuyệt đối là mã độc. Nhãn đánh giá luôn tách riêng khỏi đầu vào mô hình.

---

## 1. Trạng thái hiện tại (v1.0 — Đã hoàn thiện & Tối ưu hóa)

| Thành phần | Module chính | Trạng thái |
| --- | --- | --- |
| Tiền xử lý CSV mẫu (schema `1.0`) | `src/data/prepare.py` | Hoàn thiện |
| Adapter CTU-13 TCP/UDP + `TotPkts`/`Dur` (schema `1.1`, SQLite) | `src/data/prepare_ctu13.py`, `src/data/ctu13.py` | Hoàn thiện |
| Adapter Zeek `conn.log` (JSONL/TSV) & Sysmon (`ProcessGuid`) | `src/data/zeek.py` | Hoàn thiện |
| Baseline độ đều CV (`1/(1+CV)`) & Baseline RITA (Eq. 5) | `src/baselines/statistical.py`, `src/baselines/rita.py` | Hoàn thiện |
| HMM rời rạc (2–5 trạng thái, BIC / Likelihood, `paper` / `regularized`) | `src/models/hmm.py` | Hoàn thiện |
| CT-HMM thời gian liên tục (Exact Van Loan EM / Liu et al. 2015 + `expm`) | `src/models/ct_hmm.py` | Hoàn thiện |
| TSD hiện đại (STL robust + tự ước lượng chu kỳ ACF + chế độ bài báo) | `src/models/tsd.py` | Hoàn thiện |
| Bộ phát hiện Phổ & Entropy (FFT / Lomb-Scargle + Burstiness) | `src/models/spectral.py` | Hoàn thiện |
| Ensemble NetSpectra Sentinel mở rộng + Length Shrinkage | `src/models/ensemble.py` | Hoàn thiện |
| Đánh giá Top-$p\%$ Gray List, ROC-AUC, PR-AUC, Ablation | `src/evaluation/metrics.py`, `src/evaluate_models.py` | Hoàn thiện |
| HTTP Lab client/server & Synthetic benchmark `v1` / `v2` | `lab/`, `src/generate_synthetic_v2.py` | Hoàn thiện |
| Unit tests & GitHub Actions CI (Windows/Ubuntu, Python 3.10–3.13) | `tests/`, `.github/workflows/ci.yml` | 85 tests OK |

---

## 2. Cấu trúc thư mục chính

| Đường dẫn | Vai trò |
| --- | --- |
| `configs/default.json` | Cấu hình mặc định cho toàn bộ pipeline & các mô hình |
| `src/data/` | Tiền xử lý CSV mẫu, CTU-13 (`.binetflow`), Zeek `conn.log`, Sysmon |
| `src/baselines/` | Baseline CV (`statistical.py`) và RITA Eq. 5 (`rita.py`) |
| `src/models/` | `hmm.py`, `ct_hmm.py`, `state_scoring.py`, `tsd.py`, `spectral.py`, `ensemble.py` |
| `src/evaluation/` | `metrics.py` (Top-$p\%$, ROC-AUC, PR-AUC, confusion matrix) & `evaluate_synthetic.py` |
| `src/runner.py` | CLI thống nhất hỗ trợ cả schema `1.0` và `1.1` |
| `src/evaluate_models.py` | Benchmark đối chứng tất cả mô hình + ablation bài báo gốc vs. bản tối ưu |
| `data/synthetic/` | `smoke-v1`, `grid-v1`, `evaluation-v1`, và bộ nâng cao `evaluation-v2` (đa chu kỳ, nhiễu đột biến, jitter cao, đuôi nặng) |
| `lab/` & `scripts/` | HTTP client/server tạo lưu lượng có kiểm soát và script chuẩn hóa |
| `outputs/` | Bảng điểm, kết quả benchmark, phân tích ngưỡng CTU-13 và HTTP lab |
| `docs/` & `reports/` | Đối chiếu bài báo (`docs/methodology.md`), phân tích baseline, hợp đồng dữ liệu, báo cáo |

---

## 3. Cài đặt & Chạy thử

Yêu cầu **Python 3.10 trở lên**.

### Windows PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### Linux / Ubuntu / WSL

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
```

### Các lệnh CLI chính

```bash
# 1. Chạy tiền xử lý + baseline trên dữ liệu mẫu
python -m src.runner demo

# 2. Chạy từng mô hình (hỗ trợ cả flows.json schema 1.0 và CTU-13/Zeek schema 1.1)
python -m src.runner model --name rita
python -m src.runner model --name hmm
python -m src.runner model --name ct_hmm
python -m src.runner model --name tsd
python -m src.runner model --name spectral
python -m src.runner model --name ensemble

# 3. Chuẩn bị dữ liệu thật CTU-13 (hỗ trợ cả TCP và UDP + TotPkts + Dur)
python -m src.data.prepare_ctu13 \
  --input data/raw/ctu13/scenario-01/capture20110810.binetflow \
  --output-dir data/processed/ctu13/scenario-01 \
  --dataset-id ctu13-scenario01-v2 \
  --protocols tcp udp --min-events 5

# 4. Sinh bộ benchmark nâng cao v2 và chạy đánh giá + ablation bài báo gốc
python -m src.generate_synthetic_v2
python -m src.evaluate_models --dataset data/synthetic/evaluation-v2 --out-dir outputs/model-evaluation-v2
```

---

## 4. Phân công nhóm & Tài liệu tham khảo

| Phần việc | Thành Phát (A) | Huy Phát (B) |
| --- | --- | --- |
| Dữ liệu & Baseline | `src/data/`, `src/baselines/`, CTU-13, HTTP Lab | `src/models/` (HMM, CT-HMM, TSD, Spectral, Ensemble) |
| Đánh giá & Tích hợp | `src/evaluation/`, dữ liệu synthetic & phân tích | `src/runner.py`, `configs/`, `requirements.txt` |
| Tài liệu & Kiểm thử | `docs/baseline-analysis.md`, test dữ liệu/đánh giá | `docs/methodology.md`, test mô hình |

- Chi tiết đối chiếu bài báo gốc và các tối ưu toán học: [docs/methodology.md](docs/methodology.md)
- Phân tích baseline trên CTU-13 Scenario 1 và synthetic: [docs/baseline-analysis.md](docs/baseline-analysis.md)
- Báo cáo tổng hợp & kết quả thực nghiệm: [reports/report.md](reports/report.md)
- Nguồn tham khảo & quy trình nhóm: [docs/references.md](docs/references.md), [CONTRIBUTING.md](CONTRIBUTING.md)
