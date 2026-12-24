# Báo cáo Đồ án NT140 — Phát hiện Beaconing Không giám sát (Beaconing Threat Hunting)

## 1. Bài toán và phạm vi

Đồ án nghiên cứu bài toán **phát hiện dấu hiệu beaconing không giám sát** trong log mạng nhằm hỗ trợ chuyên viên săn lùng mối đe dọa (threat hunting) khoanh vùng kênh giao tiếp Command-and-Control (C2) của mã độc / APT mà không cần tập huấn luyện gán nhãn.

- **Bài báo tham chiếu:** Mahboubi et al., *Lurking in the shadows: Unsupervised decoding of beaconing communication for enhanced cyber threat hunting*, *Journal of Network and Computer Applications* 236 (2025), 104127 (`DOI: 10.1016/j.jnca.2025.104127`).
- **Đơn vị phân tích:** Luồng giao tiếp gom nhóm theo 4-tuple `(src_ip, dst_ip, dst_port, protocol)` cho log mạng (CSV, CTU-13, Zeek `conn.log`) và theo `ProcessGuid` cho log Windows Sysmon.
- **Ranh giới kết luận:** Điểm số trong khoảng $[0, 1]$ dùng để xếp hạng nghi vấn (gray list); điểm cao phản ánh tính chu kỳ / độ đều thời gian–dữ liệu, **không tự chứng minh là mã độc** nếu chưa đối chiếu ngữ cảnh ứng dụng (dịch vụ định kỳ hợp lệ như health-check, NTP, telemetry cũng có nhịp đều).

---

## 2. Dữ liệu và tiền xử lý

Hệ thống chuẩn hóa dữ liệu thành JSON không chứa nhãn (schema `1.0` và `1.1`) trước khi đưa vào mọi mô hình:

1. **Dữ liệu mẫu (`data/sample/connections.csv`):** 8 sự kiện / 2 nhóm dùng kiểm tra pipeline nhanh (`src/data/prepare.py`).
2. **Dữ liệu thật CTU-13 (`src/data/prepare_ctu13.py`, `src/data/ctu13.py`):** Đọc `.binetflow` bằng vùng đệm **SQLite trên đĩa** để tránh tràn RAM, hỗ trợ cả `tcp` và `udp`, trích xuất `time_deltas`, `bytes_sent` (`SrcBytes`), `total_packets` (`TotPkts`), `durations` (`Dur`), tách riêng `labels.json` để audit. Trên **CTU-13 Scenario 1 TCP**, pipeline đã xuất **11.247 nhóm** (`min_events=5`, `sha256` đã kiểm chứng).
3. **Adapter mở rộng chuẩn bài báo (`src/data/zeek.py`):** Hỗ trợ Zeek `conn.log` (JSONL & TSV) và Sysmon Event ID 3 gom nhóm theo `ProcessGuid`.
4. **Dữ liệu giả lập & HTTP Lab:**
   - `smoke-v1` (5 nhóm kiểm tra phép tính), `grid-v1` (200 nhóm khảo sát độ nhạy theo $N$ và jitter 0–40%).
   - `evaluation-v1` (80 nhóm `dev` + 80 nhóm `test`, 4 mẫu cơ bản, `bytes_sent = 500` hằng).
   - `evaluation-v2` (`src/generate_synthetic_v2.py`, **120 nhóm `dev` + 120 nhóm `test`**, `bytes_sent` & `total_packets` biến thiên thực tế, bao phủ 4 Case trong Table 1 & Sec 4 bài báo): `regular`, `jitter_30`, `noisy_periodic` (chèn outlier đột biến), `multi_periodic` (đa chu kỳ kiểu Cobalt Strike/Sliver), đối chứng với `random_arrivals`, `bursty`, và `heavy_tail_pareto`.
   - HTTP Lab (`lab/client/client.py`, `lab/server/server.py`, `outputs/http-lab/session-01/`): kiểm chứng pipeline trên HTTP thực với `regular`, `jitter`, và `legitimate_periodic`.

---

## 3. Phương pháp & Các tối ưu hiện đại so với bài báo gốc

Chi tiết toán học và bảng đối chiếu từng mục nằm tại [docs/methodology.md](../docs/methodology.md). Các nâng cấp cốt lõi so với bản gốc Mahboubi et al. (2025):

1. **Bổ sung đầy đủ Baseline đối chiếu:** Ngoài baseline CV (`1/(1+CV)`), đã triển khai **RITA Statistical Score (Eq. 5)** dùng Bowley skewness, MAD và smallness trên cả khoảng thời gian lẫn kích thước dữ liệu (`src/baselines/rita.py`).
2. **Exact CT-HMM EM (Van Loan / Liu et al., NIPS 2015):** Thay cho xấp xỉ $P_{ij}(\Delta t) \approx a_{ij}\lambda_i e^{-\lambda_i\delta t}$ của bài báo, `src/models/ct_hmm.py` tính chính xác $P(\Delta t)=\exp(Q\Delta t)$ và cập nhật ma trận sinh $Q$ bằng tích phân kỳ vọng Van Loan tối ưu phân rã trị riêng $O(n^3)$ (tự động lùi về ma trận khối $2n\times 2n$ khi $Q$ gần suy biến), hỗ trợ dải **2–5 trạng thái** chọn bằng BIC hoặc log-likelihood.
3. **Khắc phục lỗi ngược chiều điểm ở Eq. (1)–(2):** Giữ nguyên chế độ `scoring_mode="paper"` để đối chứng (ablation), đồng thời mặc định dùng công thức điều chuẩn `scoring_mode="regularized"` kết hợp độ lệch chuẩn trạng thái trội (`1/(1+CV_b)`), chặn dưới phương sai (`variance_floor`) cho chuỗi đều tuyệt đối, và hệ số độ lớn phần dư `1/(1+std(R)/level)` cho TSD.
4. **Nâng cấp TSD cổ điển lên STL Robust + Tự ước lượng chu kỳ (`src/models/tsd.py`):** Thay `seasonal_decompose` cổ điển (mất biên `NaN`, dễ méo vì outlier) bằng **STL (`robust=True`)** và tự ước lượng chu kỳ cơ bản qua **ACF chống nhiễu** (`period="auto"`).
5. **Bổ sung nhánh Phổ & Entropy hiện đại (`src/models/spectral.py`) + Length Shrinkage (`src/models/ensemble.py`):** Kết hợp **FFT / Lomb-Scargle Periodogram** (xử lý mốc thời gian không đều), **Normalized Entropy**, **MAD regularity**, và chỉ số **Goh-Barabási Burstiness**; bổ sung tùy chọn Empirical Bayes `length_shrinkage_k` chống báo nhầm từ luồng siêu ngắn (5–7 sự kiện).

---

## 4. Thiết kế đánh giá

Module `src/evaluation/metrics.py` và script `src/evaluate_models.py` triển khai đầy đủ:
- **Unsupervised Top-$p\%$ Gray List** (Section 6.3–6.4, Fig. 4 của bài báo): xếp hạng toàn bộ luồng theo điểm giảm dần và đánh giá tại $p = 20\%$ (và quét $p \in \{5\%, 10\%, 15\%, 20\%, 25\%, 30\%, 50\%\}$).
- **ROC-AUC** và **PR-AUC (Average Precision)** — đặc biệt quan trọng cho bài toán mất cân bằng lớp nghiêm trọng như CTU-13.
- **Đánh giá ngưỡng cố định trên `dev` → `test`** (chọn ngưỡng tối đa F1 → tối thiểu FPR trên `dev`, giữ nguyên áp cho `test`).

---

## 5. Kết quả thực nghiệm và phân tích

### 5.1. Benchmark cơ bản `evaluation-v1` (80 nhóm `test`, nguồn `outputs/model-evaluation-v1/summary.csv`)

| Mô hình | ROC-AUC | PR-AUC | F1 | Precision | Recall | FPR | Top-20% Prec | Thời gian (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `paper_ensemble` (Eq. 1–4 gốc) | 0.7500 | 0.6667 | 0.8000 | 0.6667 | 1.0000 | 0.5000 | 0.6875 | 8.84 |
| `rita` (Eq. 5) | 0.7887 | 0.8207 | 0.7755 | 0.6552 | 0.9500 | 0.5000 | 1.0000 | 0.02 |
| `baseline_cv` | 1.0000 | 1.0000 | 0.9744 | 1.0000 | 0.9500 | 0.0000 | 1.0000 | 0.01 |
| `hmm` (BIC + regularized) | 0.9644 | 0.9765 | 0.9333 | 1.0000 | 0.8750 | 0.0000 | 1.0000 | 17.49 |
| `ct_hmm` (Van Loan EM) | 0.9706 | 0.9814 | 0.9333 | 1.0000 | 0.8750 | 0.0000 | 1.0000 | 38.88 |
| `tsd` (STL + auto-period) | 0.9663 | 0.9674 | 0.8941 | 0.8444 | 0.9500 | 0.1750 | 1.0000 | 0.34 |
| `spectral` (FFT/Lomb-Scargle) | **1.0000** | **1.0000** | **0.9873** | **1.0000** | **0.9750** | **0.0000** | **1.0000** | **0.03** |
| `ensemble` (Modernized NSS) | 0.9875 | 0.9836 | 0.9750 | 0.9750 | 0.9750 | 0.0250 | 1.0000 | 39.25 |

### 5.2. Benchmark nâng cao `evaluation-v2` — 7 kịch bản đối kháng & đa chu kỳ (120 nhóm `test`, nguồn `outputs/model-evaluation-v2/summary.csv`)

| Mô hình | ROC-AUC | PR-AUC | F1 | Precision | Recall | FPR | Top-20% Prec | Thời gian (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `paper_ensemble` (Eq. 1–4 gốc) | 0.6160 | 0.6182 | 0.6984 | 0.6667 | 0.7333 | 0.3667 | 1.0000 | 27.53 |
| `baseline_cv` | 0.9017 | 0.9230 | 0.8462 | 1.0000 | 0.7333 | 0.0000 | 1.0000 | 0.01 |
| `rita` (Eq. 5) | 0.8864 | 0.9139 | 0.8491 | 0.9783 | 0.7500 | 0.0167 | 1.0000 | 0.03 |
| `hmm` (BIC + regularized) | 0.8092 | 0.8623 | 0.7755 | 1.0000 | 0.6333 | 0.0000 | 1.0000 | 56.02 |
| `ct_hmm` (Van Loan EM) | 0.8083 | 0.8836 | 0.8571 | 1.0000 | 0.7500 | 0.0000 | 1.0000 | 159.30 |
| `tsd` (STL + auto-period) | 0.7819 | 0.8671 | 0.7961 | 0.9535 | 0.6833 | 0.0333 | 1.0000 | 4.39 |
| **`spectral` (FFT/Lomb-Scargle)** | **1.0000** | **1.0000** | **1.0000** | **1.0000** | **1.0000** | **0.0000** | **1.0000** | **0.92** |
| **`ensemble` (Modernized NSS)** | **1.0000** | **1.0000** | **0.9916** | **1.0000** | **0.9833** | **0.0000** | **1.0000** | 164.62 |

**Phân tích sâu theo từng mẫu (`outputs/model-evaluation-v2/by_pattern.csv`):**
- **Bản gốc bài báo (`paper_ensemble`) sụp đổ trên dữ liệu nhiễu:** Công thức Eq. (2) $(d-n_a)/d$ với Z-score chuẩn gần như bất biến theo thang đo nên chấm `0.974–0.997` cho cả `bursty`, `random_arrivals`, và `heavy_tail_pareto` (FPR tới `36.7%`).
- **`baseline_cv` thất bại ở Case 2 (`noisy_periodic = 0.4114` < `random_arrivals = 0.5061`):** Chỉ vài điểm đột biến làm nổ độ lệch chuẩn.
- **`rita` (Eq. 5) thất bại ở Case 3 (`multi_periodic = 0.6365` < `bursty = 0.8044`):** Khớp đúng nhận định trong Section 5.7 của bài báo gốc.
- **`ct_hmm` Van Loan vượt `hmm` rời rạc** (F1 `0.8571` vs. `0.7755`, PR-AUC `0.8836` vs. `0.8623`), xử lý rất tốt `noisy_periodic` (`0.8956`) và `regular` (`0.9070`).
- **`tsd` (STL + ACF auto-period) bổ trợ trực tiếp cho CT-HMM ở Case 3 (`multi_periodic = 0.8374`, tối đa `0.9924`)** — nơi CT-HMM bị chia đều 50/50 giữa hai trạng thái nên điểm giảm về `0.4923`.
- **`spectral` và `ensemble` hiện đại đạt phân tách hoàn hảo (ROC-AUC = 1.0, PR-AUC = 1.0, FPR = 0.0):** Nhờ kết hợp phổ tần số FFT/Lomb-Scargle, Entropy, MAD và phạt Burstiness, tất cả 4 dạng beacon đều đạt `0.849–0.997` trong khi cả 3 dạng nền âm tính đều nằm dưới `0.67`, với tốc độ chạy nhánh `spectral` chỉ `0.92s` cho 120 luồng.

### 5.3. Đánh giá trên dữ liệu thật của bài báo: 4 kịch bản CTU-13 (`outputs/ctu13-eval/`)

Hệ thống đã tải và tiền xử lý trực tiếp **4 kịch bản CTU-13 chính thức** từ Stratosphere IPS (`mcfp.felk.cvut.cz`) bằng `prepare_ctu13.py` (cả `tcp` + `udp`, 3 đặc trưng `time_deltas + bytes_sent + total_packets`, tổng cộng 1.128.299 bản ghi Argus gốc) và chạy đánh giá độc lập qua `src/evaluate_ctu13.py` tại `min_events = 20` (khớp sát quy mô số luồng trong Table 2 của bài báo):

| Kịch bản CTU-13 | Số luồng ($\ge 20$) / Botnet | Mô hình tốt nhất trên repo (ROC-AUC / Top-20% Recall) | `ct_hmm` Van Loan (ROC-AUC / Top-20% Rec) | `tsd` STL (ROC-AUC / Top-20% Rec) | `rita` Eq. 5 (ROC-AUC / Top-20% Rec) | `paper_ensemble` Eq. 1–4 (ROC-AUC) | Bài báo Table 3 (`NSS AUC` / `"Prec"` / `Stat AUC`) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- |
| **Scenario 5** *(Virut)* | 308 / 4 | `baseline_cv`: **0.7097** (75%) · `IF`: **0.7072** (PR-AUC 0.144) | 0.6028 / 50% | **0.6299** / 50% | 0.4819 / 25% | 0.5954 | 0.65 / 50% / 0.28 |
| **Scenario 6** *(Menti)* | 1.196 / 39 *(1 CC)* | `paper_ensemble`: **0.6997** (35.9%) · `baseline_cv`: **0.6921** | 0.4510 / 10.3% | **0.6728** / 23.1% | 0.3679 / 10.3% | **0.6997** | 0.7512 / 100% / 0.29 |
| **Scenario 7** *(Sogou)* | 251 / 1 | `rita`: **0.9600** (100%, Top-5% Rec 100%) | **0.8200 / 100%** | 0.3120 / 0% | **0.9600 / 100%** | 0.1800 | 0.80 / 100% / 0.54 |
| **Scenario 12** *(NSIS.ay)* | 690 / 3 | `rita`: **0.9578** (100%, Top-5% Rec 66.7%) | **0.8292 / 100%** | 0.4968 / 0% | **0.9578 / 100%** | 0.0344 | 0.91 / 100% / 0.94 |

**Các phát hiện khoa học quan trọng từ dữ liệu CTU-13 thực tế:**

1. **Đối chiếu toán học nghiêm trọng với Table 3 của bài báo gốc:** Khi đối chiếu Table 2 và Table 3 của Mahboubi et al. (2025), cột ghi nhãn `"Precision"` trong Table 3 thực chất là **Recall (TPR) tại Top-20%** ($TP / N_{\text{bot}}$), không phải Precision thật ($TP / (TP + FP)$): ví dụ Cat 4 có 2 bot (`50%` = 1/2), Cat 5 có 4 bot (`50%` = 2/4), Cat 7 có 1 bot (`100%` = 1/1), Cat 8 có 7 bot (`71.43%` = 5/7, `Statistical` `14.29%` = 1/7), Cat 12 có 3 bot (`100%` = 3/3), HTTP có 30 bot (`93.33%` = 28/30). Trên thực tế khi Top-20% gắn cờ 51–240 luồng nhưng chỉ có 1–39 botnet, **Precision thật tại Top-20% chỉ đạt `1.6%–5.8%`** và **FPR thật khoảng `19.5%–20.4%`**. Điều này khẳng định sự cần thiết của **PR-AUC** và **Top-5% Recall** thay vì chỉ nhìn Accuracy (~80%).
2. **Nhược điểm của phép hợp `max` (Eq. 3 bài báo) trên lưu lượng nền thật:** Trên Scenario 7 và 12, `ct_hmm` Van Loan chạy đơn lẻ đạt **ROC-AUC `0.820–0.829`** và **Top-20% Recall `100%`** (vượt mức `0.80` của bài báo ở Scenario 7), nhưng khi lấy `max(ct_hmm, tsd, spectral)` thì ROC-AUC giảm xuống `0.676 / 0.619` do chỉ cần một nhánh chấm cao cho lưu lượng nền định kỳ hợp lệ (NTP/DNS/HTTP polling) là luồng nền sẽ đè lên botnet thật.
3. **Không phải mọi nhãn `Botnet` trong CTU-13 đều là beaconing C2:** Ở Scenario 6, bài báo chỉ xét 2 luồng botnet trong khi dữ liệu gốc có tới 39 nhóm mang nhãn `Botnet` (chủ yếu là quét cổng/flood, chỉ 1 nhóm có chú thích `CC`), giải thích độ chênh giữa kết quả lọc toàn bộ nhãn `Botnet` với Table 3.
4. **Hiệu quả của `length_shrinkage_k` và `max_observations`:** Trên dữ liệu CTU-13 thật tồn tại luồng nền dài tới **19.000–108.000 sự kiện**; việc bổ sung giới hạn cửa sổ liên tiếp `max_observations` giúp tránh nghẽn $O(N)$ của CT-HMM, còn `ensemble_shrunk` ($k=10$) cải thiện PR-AUC trên Scenario 5 từ `0.0452` lên `0.0754` (+67%) và ROC-AUC trên Scenario 12 từ `0.6186` lên `0.6638`.

### 5.4. Khảo sát bổ sung CTU-13 Scenario 1 TCP & HTTP Lab

- **CTU-13 Scenario 1 TCP (11.247 nhóm, `docs/baseline-analysis.md`):** Baseline CV xếp hạng toàn bộ 11.247 nhóm không lỗi; 19/20 nhóm top đầu có dưới 10 bản ghi. Khi lọc `event_count >= 20`, nhóm có chú thích `CC` cao nhất (`222.88.205.195:443`) đạt hạng 87 (`0.839341`).
- **HTTP Lab (`outputs/http-lab/session-01/summary.csv`):** `regular` (`0.9786`) và `legitimate_periodic` (`0.9783`) đạt điểm gần như nhau, khẳng định việc tách biệt beacon độc hại và tác vụ định kỳ hợp lệ cần kết hợp thêm ngữ cảnh host/process hoặc allowlist.

---

## 6. Giới hạn và hướng tiếp theo

- **Dữ liệu thật đa kịch bản:** Adapter CTU-13 (TCP/UDP + `TotPkts`/`Dur`), Zeek và Sysmon đã sẵn sàng; bước tiếp theo khi tải đủ file gốc `.binetflow` (các kịch bản 1–10, 12–13) vào `data/raw/` là chạy đánh giá trực tiếp Top-$p\%$ và PR-AUC cho toàn bộ mô hình trên máy cục bộ.
- **Lọc dịch vụ định kỳ hợp lệ:** Cần kết hợp allowlist theo domain/ASN/process và ngữ cảnh TLS/JA4/DNS ở tầng SOC/SIEM để giảm false positive từ `legitimate_periodic`.
- **Hiệu năng ở quy mô hàng chục nghìn luồng:** Với tốc độ `0.03–0.92s` cho 120 luồng, kiến trúc thực tế khuyến nghị dùng **tầng lọc nhanh 2 giai đoạn (two-stage hunting)**: chạy `spectral` + `tsd` + `rita` để sàng lọc top $5\%–20\%$ ứng viên, sau đó chạy `ct_hmm` (Van Loan) chuyên sâu trên tập ứng viên đó để đạt cân bằng tối ưu giữa độ chính xác và tốc độ.

---

## 7. Phân công và khai báo hỗ trợ AI

- Chi tiết phân công: [docs/team.md](../docs/team.md).
- Khai báo sử dụng công cụ AI: [reports/ai-disclosure.md](ai-disclosure.md).
- Danh mục tài liệu tham khảo: [docs/references.md](../docs/references.md).
