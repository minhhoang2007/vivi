import hashlib
import os
import time
import numpy as np
from scipy.signal import butter, sosfilt
import soxr
from vieneu import Vieneu

MODEL_DIR = os.environ.get("MODEL_DIR", "./models/voice/merged")
BANK_DIR = os.environ.get("BANK_DIR", "./vieneu-phone/bank")
VOICE = os.environ.get("VOICE", "Bạn tôi")   # preset name in voices_v3_turbo.json
os.makedirs(BANK_DIR, exist_ok=True)

PHRASES = [
    "Mình nghe chưa rõ, bạn nói lại nhé?",
    "Mình chưa nghe đủ thông tin.",
    "Được rồi, cần gì cứ gọi mình nhé.",
    "Mình chưa nói gì cả.",
    "Được, bạn nói lại đi, mình đang nghe.",
    "Mình chưa hỗ trợ gọi điện trực tiếp, bạn bấm gọi giúp mình nhé.",
    "Đã bật đèn.",
    "Đèn sáng rồi nhé.",
    "Đã tắt đèn.",
    "Tắt đèn rồi nhé.",
    "Đã bật Wi-Fi.",
    "Đã tắt Wi-Fi.",
    "Đã tăng âm lượng.",
    "Đã giảm âm lượng.",
    "Đã tắt tiếng.",
    "Đã mở tối đa âm lượng.",
    *[f"Âm lượng mức {k}." for k in range(1, 15)],
    "Mình sẽ nói chậm lại.",
    "Mình sẽ nói nhanh hơn.",
    "Tiếp tục phát.",
    "Đã tạm dừng.",
    "Chuyển bài tiếp theo.",
    "Quay lại bài trước.",
    "Danh sách báo thức đây.",
    "Bộ hẹn giờ đây.",
    "Bạn muốn ghi chú gì?",
    "Bạn chưa có ghi chú nào.",
    "Mở máy ảnh.",
    "Mở quay video.",
    "Mở cài đặt Bluetooth, bạn gạt công tắc giúp mình nhé.",
    "Mở cài đặt Wi-Fi.",
    "Mở cài đặt màn hình.",
    "Mở cài đặt âm thanh.",
    "Mở chế độ không làm phiền.",
    "Mở cài đặt pin.",
    "Mở cài đặt.",
    "Chưa đọc được thông báo, bạn cấp quyền cho Termux API nhé.",
    "Chưa có thông báo mới.",
    "Bạn muốn gửi qua ứng dụng nào?",
    "Nội dung tin nhắn là gì?",
    "Đã huỷ gửi tin nhắn.",
    *[f"Đã mở {a.title()}, bạn chọn người nhận nhé." for a in ["zalo", "messenger", "telegram", "whatsapp", "instagram", "discord", "facebook"]],
    "Hiện không có mạng nên mình chưa tra cứu được.",
    "Không tìm thấy kết quả phù hợp.",
    *[f"Mở {a}." for a in ["YouTube", "Zalo", "Messenger", "Facebook", "TikTok", "Instagram", "Telegram", "WhatsApp", "Discord", "Spotify", "Chrome", "Gmail", "Bản đồ", "Maps", "Camera", "Máy ảnh", "Thư viện ảnh", "Bộ sưu tập", "Cài đặt", "Đồng hồ", "Máy tính", "Lịch", "Ghi chú", "Danh bạ", "Tin nhắn", "Điện thoại", "Cửa hàng", "Termux"]],
    "Chào bạn, mình đang nghe đây.",
    "Không có gì đâu!",
    "Cảm ơn bạn nhé!",
    "Xin lỗi nhé, để mình nghe kỹ hơn.",
    "Mình là trợ lý giọng nói chạy trực tiếp trên máy của bạn.",
    "Mình bật đèn, chỉnh âm lượng, phát nhạc, hẹn giờ, báo thức, ghi chú, nhắn tin, mở ứng dụng, chỉ đường và tra cứu thông tin.",
    "Để mình kể bạn nghe chuyện vui nhé?",
    "Ra ngoài đi dạo một lát cho khuây khoả đi bạn.",
    "Nghỉ ngơi một chút, uống ngụm nước rồi làm tiếp nhé.",
    "Mệt thì nghỉ sớm đi, mai làm tiếp cũng được.",
    "Làm bát phở hay bún bò cho ấm bụng đi bạn!",
    "Mình không biết đói, nhưng bạn đi ăn ngay đi nhé.",
    "Chia nhỏ bài ra học từng phần, nghỉ năm phút rồi tiếp tục nhé.",
    "Nhớ uống đủ nước và mặc ấm cho hợp thời tiết nhé.",
    "Tuyệt vời!",
    "Mặt sấp nhé.",
    "Mặt ngửa nhé.",
    *[f"Ra mặt {k} nhé." for k in range(1, 7)],
    "Con hỏi bố: bố ơi, sao máy tính nhà mình chạy chậm thế? Bố bảo: tại nó suy nghĩ nhiều quá, giống con lúc ngồi trong phòng thi.",
    "Thầy hỏi: em hãy cho một ví dụ về sự lạc quan. Trò đáp: dạ, đặt năm cái báo thức lúc năm giờ sáng ạ.",
    "Wi-Fi nhà hàng xóm đặt tên là Đoán mật khẩu đi. Mình đoán cả buổi, hoá ra mật khẩu đúng là Đoán mật khẩu đi.",
    "Điện thoại hết pin thì cắm sạc. Mình hết pin thì đi ngủ, mà ngủ dậy mới nhớ quên cắm sạc điện thoại.",
]

sos = butter(2, 85.0, btype="high", fs=48000, output="sos")

def level_audio(x):
    x = sosfilt(sos, x).astype(np.float32)
    voiced = x[np.abs(x) > 0.01]
    rms = float(np.sqrt(np.mean(voiced ** 2))) if voiced.size else 0.0
    if rms > 1e-4:
        x = x * (0.18 / rms)
    a = np.abs(x)
    knee = 0.65
    over = a > knee
    a[over] = knee + (1.0 - knee) * np.tanh((a[over] - knee) / (1.0 - knee))
    return (np.sign(x) * a).astype(np.float32)

tts = Vieneu(mode="v3turbo", backbone_repo=MODEL_DIR, backend="onnx", onnx_dir=os.path.join(MODEL_DIR, "onnx_update"))
tts.infer("Xin chào.", voice=VOICE)

t0 = time.time()
unique = list(dict.fromkeys(PHRASES))
total_bytes = 0
for idx, phrase in enumerate(unique, 1):
    key = hashlib.sha1(phrase.strip().encode("utf-8")).hexdigest()[:16]
    out_p = os.path.join(BANK_DIR, f"{key}.pcm")
    if not os.path.exists(out_p):
        wav = np.asarray(tts.infer(phrase, voice=VOICE, apply_watermark=False), dtype=np.float32)
        wav = level_audio(wav)
        wav24 = soxr.resample(wav, 48000, 24000).astype(np.float32)
        pcm = np.clip(wav24 * 32767.0, -32768, 32767).astype(np.int16).tobytes()
        with open(out_p, "wb") as f:
            f.write(pcm)
    total_bytes += os.path.getsize(out_p)
    if idx % 20 == 0 or idx == len(unique):
        print(f"[{idx}/{len(unique)}] {time.time() - t0:.1f}s | {total_bytes / 1e6:.2f} MB")
