# Phương pháp, Đối chiếu Bài báo Gốc và Các Tối ưu Hiện đại

Tài liệu này đối chiếu chi tiết toàn văn bài báo gốc **Mahboubi et al., *Lurking in the shadows: Unsupervised decoding of beaconing communication for enhanced cyber threat hunting*, Journal of Network and Computer Applications 236 (2025), 104127 (DOI: `10.1016/j.jnca.2025.104127`, CC BY 4.0)** với bản triển khai và các cải tiến hiện đại trong repository.

## 1. Luồng xử lý tổng quát

1. **Thu thập & tiền xử lý (`src/data/`):**
   - CSV mẫu (`prepare.py`, schema `1.0`).
   - CTU-13 `.binetflow` (`prepare_ctu13.py` / `ctu13.py`, schema `1.1`, đệm SQLite trên đĩa, hỗ trợ cả TCP/UDP, trích xuất `time_deltas`, `bytes_sent`, `total_packets`, `durations`, tách riêng `labels.json`).
   - Zeek `conn.log` (JSONL & TSV) và Windows Sysmon Event ID 3 gom nhóm theo `ProcessGuid` (`src/data/zeek.py`, bám sát Section 6.1.2–6.1.3 của bài báo).
2. **Chấm điểm không giám sát (`src/baselines/`, `src/models/`):**
   - Baseline độ đều CV (`src/baselines/statistical.py`).
   - Baseline thống kê RITA theo Eq. (5) (`src/baselines/rita.py`).
   - Mô hình trạng thái ẩn rời rạc HMM (`src/models/hmm.py`) và thời gian liên tục CT-HMM (`src/models/ct_hmm.py`).
   - Phân rã chuỗi thời gian TSD hiện đại dùng STL + tự ước lượng chu kỳ (`src/models/tsd.py`).
   - Bộ phát hiện Phổ & Entropy hiện đại FFT / Lomb-Scargle (`src/models/spectral.py`).
   - Kết hợp NetSpectra Sentinel mở rộng (`src/models/ensemble.py`).
3. **Đánh giá độc lập (`src/evaluation/metrics.py`, `src/evaluate_models.py`):**
   - Ghép nhãn sau khi chấm điểm theo `flow_id`.
   - Hỗ trợ cả **Top-$p\%$ Gray List không giám sát** (Section 6.3–6.4, Fig. 4 của bài báo), **ROC-AUC**, **PR-AUC (Average Precision)** cho tập cực mất cân bằng, lẫn chọn ngưỡng trên tập `dev`.

## 2. Bảng đối chiếu chi tiết với Bài báo gốc (JNCA 2025)

| Thành phần | Bài báo gốc (Mahboubi et al., JNCA 2025) | Triển khai & Tối ưu trong Repo | Khác biệt & Tác động |
| --- | --- | --- | --- |
| **Gom nhóm & nguồn log** *(Sec 5.3, 6.1)* | 4-tuple `(SrcIP, DstIP, DstPort, Proto)` cho CTU-13 (TCP/UDP) & Zeek HTTP; `ProcessGuid` cho Sysmon. | Đã hỗ trợ đủ CSV mẫu, CTU-13 TCP/UDP (`prepare_ctu13.py`), Zeek JSONL/TSV và Sysmon (`zeek.py`); `runner.py` đọc cả schema `1.0` và `1.1`. | Khớp đầy đủ giao thức dữ liệu bài báo; giữ ranh giới nhãn độc lập. |
| **Đặc trưng** *(Sec 5.3)* | Vector theo luồng: `time_deltas`, dung lượng (`bytes` / `total packets`), `duration`. | `time_deltas`, `bytes_sent` mặc định; đã bổ sung `total_packets` (`TotPkts`) và `durations` (`Dur`), cấu hình linh hoạt qua `features`. | Cho phép mở rộng sang đa đặc trưng trên dữ liệu thật mà không sửa lõi mô hình. |
| **Baseline thống kê** *(Sec 6.2, Eq. 5)* | RITA: $\text{avg}(\text{Bowley skewness}, \text{MAD}, \text{smallness})$, TRUSTED, EIF. | Có cả baseline CV (`statistical.py`) lẫn **RITA Eq. (5)** (`src/baselines/rita.py`). | Đối chiếu trực tiếp được với chuẩn RITA của bài báo. |
| **HMM** *(Sec 5.6, App. B)* | `hmmlearn`, dải **2–5 trạng thái**, chọn bằng **log-likelihood cao nhất**, điểm Eq. (1) $n_b / d$. | `src/models/hmm.py`: hỗ trợ `n_states = 5`, chọn trạng thái bằng `bic` (mặc định), `likelihood` (bài báo), hoặc `fixed`; điểm `regularized` (mặc định) hoặc `paper` (Eq. 1). | Khắc phục lỗi ngược chiều điểm của Eq. (1) bằng hệ số $\frac{1}{1+\text{CV}_b}$ và chặn dưới phương sai, đồng thời giữ chế độ `paper` cho ablation. |
| **CT-HMM** *(Sec 3.3)* | Lý thuyết dùng xấp xỉ $P_{ij}(\Delta t) \approx a_{ij}\lambda_i e^{-\lambda_i \delta t}$ và M-step $\lambda_i = \frac{\sum p_i}{\sum \delta t\, p_i}$; thực nghiệm mô tả bằng `hmmlearn`. | `src/models/ct_hmm.py`: tính **chính xác** $P(\Delta t)=\exp(Q\Delta t)$ (`expm`) và cài đặt **Exact CT-HMM EM qua Van Loan / phân rã trị riêng Liu et al. (2015)** (`q_update="van_loan"`), giữ thêm `update_generator` (`q_update="first_order"`). | Chính xác toán học hơn xấp xỉ của bài báo, tốc độ tương đương `hmmlearn` nhờ phân rã trị riêng $O(n^3)$ và `expm` theo lô $\Delta t$ duy nhất. |
| **TSD** *(Sec 5.5, 6.4, Eq. 2)* | `seasonal_decompose` cổ điển (moving average), chu kỳ cố định, Z-score chuẩn (mean/std), điểm Eq. (2) $(d-n_a)/d$. | `src/models/tsd.py`: nâng cấp lên **STL robust (Loess)** (`decomposition="stl"`), **tự ước lượng chu kỳ bằng ACF chống nhiễu** (`period="auto"`), robust MAD z-score và nhân hệ số độ lớn phần dư $\frac{1}{1+\text{std}(R)/\text{level}}$ (giữ `classical` + `paper` để đối chứng). | Chống nhiễu đột biến (outlier) vượt trội, không mất điểm biên (`NaN`), và khắc phục lỗi công thức Eq. (2) cho điểm ~1.0 trên mọi nhiễu đối xứng. |
| **Phổ & Entropy** *(Bổ sung 2025–2026)* | Bài báo không dùng phân tích miền tần số hay entropy. | `src/models/spectral.py`: kết hợp **FFT / Lomb-Scargle Periodogram** (chuỗi thời gian không đều), **Normalized Entropy**, **Robust MAD**, và chỉ số **Goh-Barabási Burstiness**. | Bắt tốt cả jitter cao ($\pm 30\%$), nhiễu đột biến (Case 2) và đa chu kỳ (Case 3) với tốc độ < 1 ms/luồng. |
| **Kết hợp (Ensemble)** *(Eq. 3–4)* | $\text{fea\_score} = \max(\text{hmm}, \text{tsd})$, $\text{b\_score} = \text{avg}(\text{fea\_score})$. | `src/models/ensemble.py`: giữ đúng `max` theo đặc trưng rồi `mean`, bổ sung nhánh thứ 3 (`use_spectral`), chính sách `fallback`/`strict`, và tùy chọn **Empirical Bayes length shrinkage** (`length_shrinkage_k`). | Giảm cảnh báo nhầm từ các luồng siêu ngắn (5–7 sự kiện) khi triển khai thực chiến. |
| **Đánh giá** *(Sec 6.3–6.4, Fig. 3–4)* | Unsupervised **Top-$p\%$ Gray List** ($p=20\%$, quét từ $5\%$), ROC-AUC, Precision, ACC, FPR. | `src/evaluation/metrics.py` & `src/evaluate_models.py`: hỗ trợ đầy đủ **Top-$p\%$ Gray List**, **ROC-AUC**, **PR-AUC (Average Precision)**, `roc_curve_points`, và ngưỡng `dev`. | PR-AUC khắc phục ảo giác của Accuracy/ROC-AUC trên dữ liệu cực mất cân bằng như CTU-13 (0.02% botnet). |

## 3. Chi tiết các cải tiến toán học so với bài báo

### 3.1. Điểm trạng thái ẩn (`src/models/state_scoring.py`)

Công thức gốc của bài báo (Eq. 1) là $S_{\text{paper}} = n_b / d$. Thực nghiệm đối chứng cho thấy công thức này đo *độ lệch phân bổ trạng thái* chứ không đo *độ đều*: lưu lượng ngẫu nhiên phân phối mũ dễ bị gom vào 1 trạng thái "khoảng ngắn" lớn nên đạt $n_b/d$ cao hơn cả beacon có jitter.

Repo dùng mặc định công thức điều chuẩn (`scoring_mode="regularized"`):

$$S = \frac{n_b}{d} \cdot \frac{1}{1 + \text{CV}_b}, \qquad \text{CV}_b = \frac{\sigma_b}{|\mu_b|}$$

Kết hợp chọn số trạng thái $k \in \{1, \dots, n_{\text{states}}\}$ bằng **BIC** và chặn dưới phương sai theo thang đo `(variance_floor_ratio · max(|mean|, std))²` (mặc định `1e-3`) giúp các chuỗi đều tuyệt đối (zero-variance) đạt điểm ~`0.999` thay vì bị bỏ qua. Chế độ `scoring_mode="paper"` + `state_selection="likelihood"` được giữ lại để chạy ablation study.

### 3.2. CT-HMM: Exact Van Loan EM vs. Xấp xỉ bậc một (`src/models/ct_hmm.py`)

Bài báo gốc (Sec 3.3) xấp xỉ xác suất chuyển trạng thái $P_{ij}(\Delta t) \approx a_{ij}\lambda_i e^{-\lambda_i \delta t}$ và cập nhật $Q$ theo tốc độ thô. Repo cài đặt chính xác $P(\Delta t) = \exp(Q\Delta t)$ và hỗ trợ hai chế độ cập nhật ma trận sinh $Q$:

1. **`q_update="van_loan"` (mặc định — Exact CT-HMM EM):** Tính chính xác thời gian lưu kỳ vọng $\mathbb{E}[T_a \mid X_k, X_{k+1}]$ và số lần nhảy kỳ vọng $\mathbb{E}[N_{ab} \mid X_k, X_{k+1}]$ bằng tích phân ma trận Van Loan $\int_0^{\Delta t} e^{Qs} E_{ab} e^{Q(\Delta t - s)} ds$ (Metzner et al. 2007; Liu et al. 2015). Để đạt tốc độ cao với $k \le 5$, hàm `_van_loan_integrals_eigen` sử dụng phép phân rã trị riêng $O(n^3)$ (Liu et al., NIPS 2015) và tự động lùi về ma trận khối $2n \times 2n$ Van Loan `expm` (`_van_loan_integrals_block_expm`) khi ma trận $Q$ gần suy biến.
2. **`q_update="first_order"` (`update_generator`):** Phép xấp xỉ bậc một nhanh:
   $$q_{ij} = \frac{N_{ij} + \varepsilon}{T_i + \varepsilon}, \quad N_{ij} = \sum_k \xi_k(i, j), \quad T_i = \sum_k \gamma_k(i)\,\Delta t_k$$
   Chấp nhận tối đa một bước nhảy trong mỗi khoảng $\Delta t_k$ và quy toàn bộ $\Delta t_k$ cho trạng thái đầu khoảng; chính xác khi $q_{ij}\Delta t \ll 1$.

Cả hai chế độ đều dùng forward-backward chuẩn hóa từng bước (Rabiner) có fallback sang log-space và `expm` theo lô trên tập $\Delta t$ dương duy nhất.

### 3.3. TSD hiện đại: STL Robust & Tự ước lượng chu kỳ (`src/models/tsd.py`)

- Thay `seasonal_decompose` cổ điển (moving average, tạo `NaN` ở biên và bị méo nặng khi có outlier) bằng **STL (`STL(..., robust=True)`)** (`decomposition="stl"`).
- Thay chu kỳ gán cứng bằng **tự ước lượng chu kỳ cơ bản (`period="auto"`)** dựa trên hàm tự tương quan (ACF) sau khi cắt biên outlier `[p05, p95]`, cho phép tự bắt đúng chu kỳ 2 ở beacon đa chu kỳ (Case 3) ngay cả khi có đột biến nhiễu.
- Điểm phần dư (`scoring_mode="regularized"`):
  $$\text{score} = \left(1 - \frac{n_a}{d}\right) \cdot \frac{1}{1 + \text{std}(R) / \text{level}}$$
  với $n_a$ đếm qua z-score vững (median & $1.4826 \cdot \text{MAD}$). Chế độ `decomposition="classical"` + `scoring_mode="paper"` giữ nguyên Eq. (2) của bài báo để đối chiếu.

### 3.4. Bộ phát hiện Phổ & Entropy (`src/models/spectral.py`) và Độ tin cậy theo độ dài (`ensemble.py`)

- **Spectral & Entropy:** Kết hợp độ đều vững MAD (bắt Case 1 & Case 2 có nhiễu đột biến), nồng độ năng lượng phổ FFT / **Lomb-Scargle Periodogram** + Entropy chuẩn hóa (bắt Case 3 đa chu kỳ), cùng hệ số phạt **Goh-Barabási Burstiness** để loại lưu lượng `bursty` và đuôi nặng (`heavy_tail_pareto`).
- **Length Shrinkage (tùy chọn trong `ensemble.py`):** Khi bật `length_shrinkage_k > 0`, điểm luồng được co về mức trung tính `0.5` theo trọng số $N / (N + k)$ để hạn chế các luồng ngắn 5–7 sự kiện chiếm trọn Top-$p\%$ trên dữ liệu mạng thật (như đã phát hiện trên CTU-13 Scenario 1).
