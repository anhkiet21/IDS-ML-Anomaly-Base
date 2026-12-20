# ỨNG DỤNG MACHINE LEARNING VÀO HỆ THỐNG PHÁT HIỆN XÂM NHẬP DỰA TRÊN BẤT THƯỜNG<br>(ANOMALY-BASED IDS)

Dự án dùng dữ liệu mạng **CICIDS2017** để so sánh hai mô hình **Isolation Forest (IF)** và **Autoencoder (AE)**. Mỗi mô hình học từ lưu lượng bình thường, sau đó chấm điểm các bản ghi mới để phát hiện dấu hiệu tấn công.

Câu hỏi chính: **Thêm thông tin hành vi theo phút có giúp phát hiện tấn công tốt hơn không?**

## 1. Các khái niệm cần biết

| Từ dùng trong dự án | Hiểu đơn giản |
| --- | --- |
| Flow | Một bản ghi tóm tắt luồng liên lạc mạng, có thời gian, cổng và các số liệu lưu lượng. |
| Đặc trưng | Một thông tin dạng số mà mô hình đọc, ví dụ thời lượng flow hoặc số gói tin. |
| BENIGN | Lưu lượng bình thường. |
| ATTACK | Lưu lượng tấn công. |
| Điểm bất thường | Số do mô hình tính; điểm càng cao thì bản ghi càng khác dữ liệu bình thường đã học. |
| Ngưỡng | Mốc để quyết định điểm nào được xem là bất thường. |

## 2. Từ dữ liệu gốc đến đầu vào mô hình

```mermaid
flowchart TD
    RAW["8 CSV CICIDS2017"] --> CLEAN["Giữ dòng đủ nhãn và thời gian<br/>Loại event trùng"]
    CLEAN --> BEHAVIOR["Tính 8 đặc trưng hành vi<br/>theo cửa sổ 1 phút hoàn tất"]
    BEHAVIOR --> SPLIT["Chia nguyên nhóm phút thành 4 tập<br/>Train / Development / Calibration / Test"]
    SPLIT --> BASE["Học median và chọn cột cơ bản<br/>chỉ trên Train BENIGN"]
    BASE --> AB["Tạo A: đặc trưng flow<br/>Tạo B: flow + 8 đặc trưng hành vi"]
    AB --> CORR["Lọc tương quan Pearson<br/>chỉ học trên Train BENIGN"]
    CORR --> IF["Đầu vào IF<br/>Giữ nguyên thang giá trị"]
    CORR --> TRANSFORM["Signed log1p + RobustScaler<br/>Scaler chỉ fit trên Train BENIGN"]
    TRANSFORM --> AE["Đầu vào AE"]
```

Các đặc trưng hành vi mô tả cách một máy giao tiếp trong cùng phút, chẳng hạn số flow từ một nguồn, số cổng đích khác nhau hoặc số máy đích khác nhau. Cần đủ dữ liệu của phút để tính các bộ đếm này.

Khi chọn cột, dự án điền giá trị thiếu bằng median, bỏ cột không hữu ích hoặc trùng lặp, rồi loại bớt cột tương quan cao với ngưỡng `0,85`. Các quyết định này được học từ Train BENIGN và áp dụng cho các tập còn lại.

Trong lần chạy tham chiếu `run_02`:

| Kết quả chuẩn bị | Số lượng |
| --- | ---: |
| Flow sau làm sạch và loại event trùng | 2.830.540 |
| Cột flow sau chọn cột cơ bản | 64 |
| Bộ A sau lọc tương quan | 39 cột flow |
| Bộ B sau lọc tương quan | 39 cột flow + 8 cột hành vi = 47 cột |

Đây là số liệu của lần chạy đã lưu; lần chạy mới tính lại theo dữ liệu đầu vào. Nhãn và thông tin định danh dùng để chia tập, đối chiếu hoặc đánh giá, không được đưa vào vector đặc trưng của mô hình.

## 3. Vì sao có hai mô hình và hai bộ dữ liệu?

**IF** dùng nhiều cây chia dữ liệu. Bản ghi khác biệt thường dễ bị tách riêng hơn, nên có điểm bất thường cao hơn.

**AE** là mạng học cách tái tạo đầu vào bình thường. Khi bản ghi được tái tạo kém, sai số lớn và điểm bất thường cao hơn. Trước khi vào AE, signed log1p giúp giảm độ chênh lệch giá trị lớn, còn RobustScaler đưa các cột về thang đo phù hợp hơn.

| Trường hợp | Mô hình | Thông tin đầu vào |
| --- | --- | --- |
| IF trên A | Isolation Forest | Chỉ đặc trưng flow. |
| IF trên B, còn gọi IF+8 | Isolation Forest | Flow và hành vi theo phút. |
| AE trên A | Autoencoder | Chỉ đặc trưng flow, đã biến đổi cho AE. |
| AE trên B, còn gọi AE+8 | Autoencoder | Flow và hành vi, đã biến đổi cho AE. |

**IF và AE được huấn luyện, chấm điểm và đánh giá độc lập.** So sánh A với B trong cùng mô hình giúp quan sát tác động của tám đặc trưng hành vi. Quy trình còn so sánh cấu hình khởi đầu với cấu hình đã điều chỉnh và chạy nhiều seed để xem kết quả thay đổi thế nào giữa các lần huấn luyện.

## 4. Bốn tập dữ liệu dùng vào lúc nào?

Chia theo **nguyên nhóm phút**, với tỷ lệ mục tiêu **60% / 10% / 10% / 20%**. Một phút chỉ thuộc một tập; số dòng thực tế có thể lệch tỷ lệ mục tiêu. Đây là chia nhóm phút để cân đối nhãn, không phải chia trước–sau theo thời gian.

```mermaid
flowchart LR
    TRAIN["1. Train BENIGN<br/>Học tiền xử lý và huấn luyện"] --> DEV["2. Development<br/>Chọn cấu hình mô hình"]
    DEV --> LOCK["Khóa cấu hình và checkpoint"]
    LOCK --> CAL["3. Calibration BENIGN<br/>Tính ngưỡng cuối Q99"]
    CAL --> TEST["4. Test<br/>Giữ ngưỡng để dự đoán và đánh giá"]
```

| Tập | Công việc chính |
| --- | --- |
| **Train** | Chỉ dùng BENIGN để học tiền xử lý và huấn luyện IF/AE. ATTACK vẫn được lưu nhưng không tham gia fit. |
| **Development** | Thử và chọn cấu hình IF, kiến trúc/tham số AE. BENIGN dùng chọn checkpoint AE; toàn tập có cả ATTACK dùng đánh giá để chọn cấu hình. |
| **Calibration** | Sau khi khóa lựa chọn, chỉ dùng BENIGN để tính ngưỡng quyết định cuối cho từng mô hình đã huấn luyện. |
| **Test** | Dùng cấu hình và ngưỡng đã chốt để đo khả năng phát hiện tấn công và cảnh báo nhầm. |

## 5. Mô hình quyết định ATTACK thế nào?

Ngưỡng cuối là **Q99**, tức phân vị 99% của điểm trên Calibration BENIGN. Trong mã, phân vị được tính bằng `method="higher"`.

```text
Điểm > ngưỡng  → dự đoán ATTACK
Điểm ≤ ngưỡng  → dự đoán BENIGN
```

Ví dụ: nếu ngưỡng là `0,70`, điểm `0,85` được dự đoán ATTACK; điểm `0,70` hoặc `0,40` được dự đoán BENIGN. Đây chỉ là ví dụ minh họa, mỗi mô hình có ngưỡng riêng.

Q99 hướng đến mức cảnh báo nhầm khoảng 1% trên Calibration BENIGN; tỷ lệ cảnh báo nhầm trên Test phải đo riêng, có thể khác 1%.

Kết quả được đọc qua **Recall** (phát hiện được bao nhiêu tấn công), **FPR** (bao nhiêu lưu lượng bình thường bị báo nhầm), **Precision** (bao nhiêu cảnh báo đúng là tấn công) và **F1** (kết hợp Precision với Recall). Dự án cũng xem Recall theo từng loại tấn công.

## 6. Mở file nào để theo dõi dự án?

| File / thư mục | Nội dung |
| --- | --- |
| [01_data_preparation.ipynb](notebooks/01_data_preparation.ipynb) | Làm sạch, tạo hành vi, chia tập và xuất đầu vào IF/AE. |
| [02a_if_model_development.ipynb](notebooks/02a_if_model_development.ipynb) | Thử và chọn cấu hình IF trên B. |
| [02b_ae_architecture_search.ipynb](notebooks/02b_ae_architecture_search.ipynb) | Thử và chọn kiến trúc/tham số AE trên B. |
| [03_test_evaluation.ipynb](notebooks/03_test_evaluation.ipynb) | Fit các trường hợp A/B còn thiếu, khóa checkpoint, tính ngưỡng, đánh giá Test và kiểm chứng. |
| [04_result_analysis.ipynb](notebooks/04_result_analysis.ipynb) | Đọc kết quả, vẽ biểu đồ và phân tích so sánh. |
| [data/README.md](data/README.md) | Hướng dẫn các thư mục dữ liệu. |
| [data/FILE_CATALOG.md](data/FILE_CATALOG.md) | Vai trò, bước tạo và thời gian trên máy của từng file dữ liệu hiện có. |
| `outputs/` | Kết quả huấn luyện, checkpoint, dự đoán, bảng đánh giá và báo cáo kiểm chứng của từng baseline. |

## 7. Cài đặt và chạy

Dùng Windows x64, PowerShell và CPython 3.13 x64; script thiết lập cũng hỗ trợ CPython 3.12 x64. Pipeline mặc định chạy trên CPU. Lần cài đầu cần kết nối mạng để tải các thư viện trong [requirements.txt](requirements.txt).

1. Mở PowerShell tại thư mục gốc dự án và thiết lập môi trường:

   ```powershell
   .\setup-env.bat
   ```

2. Đặt đủ tám CSV CICIDS2017 có metadata flow vào `data/raw/`. Xem [hướng dẫn dữ liệu nguồn](data/raw/README.md). Pipeline không tự tải dataset.

3. Chạy toàn bộ quy trình:

   ```powershell
   .\run-all-notebooks.bat
   ```

Nếu chỉ cần chuẩn bị dữ liệu, chạy:

```powershell
.\prepare-datasets.bat
```

Mỗi lượt chuẩn bị mới tạo một baseline riêng để giữ dữ liệu và kết quả cùng lần chạy. Mã nguồn, notebook và tài liệu được lưu trong Git; CSV nguồn, ma trận xử lý, môi trường Python và kết quả huấn luyện được bỏ qua theo [.gitignore](.gitignore). Sau khi clone, cần cài môi trường, đặt dữ liệu nguồn và chạy pipeline để có các đầu ra.

Dự án hiện xử lý và đánh giá **ngoại tuyến trên CSV**. Quy trình chưa phải hệ thống bắt gói và cảnh báo trực tiếp. Hướng dẫn cài đặt, lệnh chạy và kết quả chi tiết nằm trong [tài liệu chi tiết](docs/TAI_LIEU_CHI_TIET.md).
# ỨNG DỤNG MACHINE LEARNING VÀO HỆ THỐNG PHÁT HIỆN XÂM NHẬP DỰA TRÊN BẤT THƯỜNG<br>(ANOMALY-BASED IDS)

Dự án dùng dữ liệu mạng **CICIDS2017** để so sánh hai mô hình **Isolation Forest (IF)** và **Autoencoder (AE)**. Mỗi mô hình học từ lưu lượng bình thường, sau đó chấm điểm các bản ghi mới để phát hiện dấu hiệu tấn công.

Câu hỏi chính: **Thêm thông tin hành vi theo phút có giúp phát hiện tấn công tốt hơn không?**

## 1. Các khái niệm cần biết

| Từ dùng trong dự án | Hiểu đơn giản |
| --- | --- |
| Flow | Một bản ghi tóm tắt luồng liên lạc mạng, có thời gian, cổng và các số liệu lưu lượng. |
| Đặc trưng | Một thông tin dạng số mà mô hình đọc, ví dụ thời lượng flow hoặc số gói tin. |
| BENIGN | Lưu lượng bình thường. |
| ATTACK | Lưu lượng tấn công. |
| Điểm bất thường | Số do mô hình tính; điểm càng cao thì bản ghi càng khác dữ liệu bình thường đã học. |
| Ngưỡng | Mốc để quyết định điểm nào được xem là bất thường. |

## 2. Từ dữ liệu gốc đến đầu vào mô hình

```mermaid
flowchart TD
    RAW["8 CSV CICIDS2017"] --> CLEAN["Giữ dòng đủ nhãn và thời gian<br/>Loại event trùng"]
    CLEAN --> BEHAVIOR["Tính 8 đặc trưng hành vi<br/>theo cửa sổ 1 phút hoàn tất"]
    BEHAVIOR --> SPLIT["Chia nguyên nhóm phút thành 4 tập<br/>Train / Development / Calibration / Test"]
    SPLIT --> BASE["Học median và chọn cột cơ bản<br/>chỉ trên Train BENIGN"]
    BASE --> AB["Tạo A: đặc trưng flow<br/>Tạo B: flow + 8 đặc trưng hành vi"]
    AB --> CORR["Lọc tương quan Pearson<br/>chỉ học trên Train BENIGN"]
    CORR --> IF["Đầu vào IF<br/>Giữ nguyên thang giá trị"]
    CORR --> TRANSFORM["Signed log1p + RobustScaler<br/>Scaler chỉ fit trên Train BENIGN"]
    TRANSFORM --> AE["Đầu vào AE"]
```

Các đặc trưng hành vi mô tả cách một máy giao tiếp trong cùng phút, chẳng hạn số flow từ một nguồn, số cổng đích khác nhau hoặc số máy đích khác nhau. Cần đủ dữ liệu của phút để tính các bộ đếm này.

Khi chọn cột, dự án điền giá trị thiếu bằng median, bỏ cột không hữu ích hoặc trùng lặp, rồi loại bớt cột tương quan cao với ngưỡng `0,85`. Các quyết định này được học từ Train BENIGN và áp dụng cho các tập còn lại.

Trong lần chạy tham chiếu `run_02`:

| Kết quả chuẩn bị | Số lượng |
| --- | ---: |
| Flow sau làm sạch và loại event trùng | 2.830.540 |
| Cột flow sau chọn cột cơ bản | 64 |
| Bộ A sau lọc tương quan | 39 cột flow |
| Bộ B sau lọc tương quan | 39 cột flow + 8 cột hành vi = 47 cột |

Đây là số liệu của lần chạy đã lưu; lần chạy mới tính lại theo dữ liệu đầu vào. Nhãn và thông tin định danh dùng để chia tập, đối chiếu hoặc đánh giá, không được đưa vào vector đặc trưng của mô hình.

## 3. Vì sao có hai mô hình và hai bộ dữ liệu?

**IF** dùng nhiều cây chia dữ liệu. Bản ghi khác biệt thường dễ bị tách riêng hơn, nên có điểm bất thường cao hơn.

**AE** là mạng học cách tái tạo đầu vào bình thường. Khi bản ghi được tái tạo kém, sai số lớn và điểm bất thường cao hơn. Trước khi vào AE, signed log1p giúp giảm độ chênh lệch giá trị lớn, còn RobustScaler đưa các cột về thang đo phù hợp hơn.

| Trường hợp | Mô hình | Thông tin đầu vào |
| --- | --- | --- |
| IF trên A | Isolation Forest | Chỉ đặc trưng flow. |
| IF trên B, còn gọi IF+8 | Isolation Forest | Flow và hành vi theo phút. |
| AE trên A | Autoencoder | Chỉ đặc trưng flow, đã biến đổi cho AE. |
| AE trên B, còn gọi AE+8 | Autoencoder | Flow và hành vi, đã biến đổi cho AE. |

**IF và AE được huấn luyện, chấm điểm và đánh giá độc lập.** So sánh A với B trong cùng mô hình giúp quan sát tác động của tám đặc trưng hành vi. Quy trình còn so sánh cấu hình khởi đầu với cấu hình đã điều chỉnh và chạy nhiều seed để xem kết quả thay đổi thế nào giữa các lần huấn luyện.

## 4. Bốn tập dữ liệu dùng vào lúc nào?

Chia theo **nguyên nhóm phút**, với tỷ lệ mục tiêu **60% / 10% / 10% / 20%**. Một phút chỉ thuộc một tập; số dòng thực tế có thể lệch tỷ lệ mục tiêu. Đây là chia nhóm phút để cân đối nhãn, không phải chia trước–sau theo thời gian.

```mermaid
flowchart LR
    TRAIN["1. Train BENIGN<br/>Học tiền xử lý và huấn luyện"] --> DEV["2. Development<br/>Chọn cấu hình mô hình"]
    DEV --> LOCK["Khóa cấu hình và checkpoint"]
    LOCK --> CAL["3. Calibration BENIGN<br/>Tính ngưỡng cuối Q99"]
    CAL --> TEST["4. Test<br/>Giữ ngưỡng để dự đoán và đánh giá"]
```

| Tập | Công việc chính |
| --- | --- |
| **Train** | Chỉ dùng BENIGN để học tiền xử lý và huấn luyện IF/AE. ATTACK vẫn được lưu nhưng không tham gia fit. |
| **Development** | Thử và chọn cấu hình IF, kiến trúc/tham số AE. BENIGN dùng chọn checkpoint AE; toàn tập có cả ATTACK dùng đánh giá để chọn cấu hình. |
| **Calibration** | Sau khi khóa lựa chọn, chỉ dùng BENIGN để tính ngưỡng quyết định cuối cho từng mô hình đã huấn luyện. |
| **Test** | Dùng cấu hình và ngưỡng đã chốt để đo khả năng phát hiện tấn công và cảnh báo nhầm. |

## 5. Mô hình quyết định ATTACK thế nào?

Ngưỡng cuối là **Q99**, tức phân vị 99% của điểm trên Calibration BENIGN. Trong mã, phân vị được tính bằng `method="higher"`.

```text
Điểm > ngưỡng  → dự đoán ATTACK
Điểm ≤ ngưỡng  → dự đoán BENIGN
```

Ví dụ: nếu ngưỡng là `0,70`, điểm `0,85` được dự đoán ATTACK; điểm `0,70` hoặc `0,40` được dự đoán BENIGN. Đây chỉ là ví dụ minh họa, mỗi mô hình có ngưỡng riêng.

Q99 hướng đến mức cảnh báo nhầm khoảng 1% trên Calibration BENIGN; tỷ lệ cảnh báo nhầm trên Test phải đo riêng, có thể khác 1%.

Kết quả được đọc qua **Recall** (phát hiện được bao nhiêu tấn công), **FPR** (bao nhiêu lưu lượng bình thường bị báo nhầm), **Precision** (bao nhiêu cảnh báo đúng là tấn công) và **F1** (kết hợp Precision với Recall). Dự án cũng xem Recall theo từng loại tấn công.

## 6. Mở file nào để theo dõi dự án?

| File / thư mục | Nội dung |
| --- | --- |
| [01_data_preparation.ipynb](notebooks/01_data_preparation.ipynb) | Làm sạch, tạo hành vi, chia tập và xuất đầu vào IF/AE. |
| [02a_if_model_development.ipynb](notebooks/02a_if_model_development.ipynb) | Thử và chọn cấu hình IF trên B. |
| [02b_ae_architecture_search.ipynb](notebooks/02b_ae_architecture_search.ipynb) | Thử và chọn kiến trúc/tham số AE trên B. |
| [03_test_evaluation.ipynb](notebooks/03_test_evaluation.ipynb) | Fit các trường hợp A/B còn thiếu, khóa checkpoint, tính ngưỡng, đánh giá Test và kiểm chứng. |
| [04_result_analysis.ipynb](notebooks/04_result_analysis.ipynb) | Đọc kết quả, vẽ biểu đồ và phân tích so sánh. |
| `outputs/` | Kết quả huấn luyện, checkpoint, dự đoán, bảng đánh giá và báo cáo kiểm chứng của từng baseline. |

## 7. Cài đặt và chạy

Dùng Windows x64, PowerShell và CPython 3.13 x64; script thiết lập cũng hỗ trợ CPython 3.12 x64. Pipeline mặc định chạy trên CPU. Lần cài đầu cần kết nối mạng để tải các thư viện trong [requirements.txt](requirements.txt).

1. Mở PowerShell tại thư mục gốc dự án và thiết lập môi trường:

   ```powershell
   .\setup-env.bat
   ```

2. Đặt đủ tám CSV CICIDS2017 có metadata flow vào `data/raw/`.

3. Chạy toàn bộ quy trình:

   ```powershell
   .\run-all-notebooks.bat
   ```

Nếu chỉ cần chuẩn bị dữ liệu, chạy:

```powershell
.\prepare-datasets.bat
```


