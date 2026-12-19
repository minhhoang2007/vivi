"""Test cases for the Vietnamese command router (no phone needed).
Run:  python test_router.py   -> prints the misrouted sentences and the pass rate.
Each case: the spoken sentence, the expected tool, and the arguments that must match.
"""
import os
import sys

CASES = [
    # flashlight / wifi
    ("bật đèn pin", "flashlight", {"on": True}), ("tắt đèn đi", "flashlight", {"on": False}),
    ("ê bật cái đèn lên coi", "flashlight", {"on": True}), ("tối quá", "flashlight", {"on": True}),
    ("soi đèn giúp tao", "flashlight", {"on": True}), ("tắt cái đèn ni đi", "flashlight", {"on": False}),
    ("bật wifi lên", "wifi", {"on": True}), ("tắt wifi đi cho đỡ tốn pin", "wifi", {"on": False}),
    # volume
    ("âm lượng tối đa", "volume", {"level": 15}), ("to tiếng lên", "volume", {"delta": 3}),
    ("vặn nhỏ âm lượng xuống", "volume", {"delta": -3}), ("âm lượng năm", "volume", {"level": 5}),
    ("im lặng đi tao đang học", "volume", {"level": 0}), ("cho âm lượng lên mười", "volume", {"level": 10}),
    ("nhỏ tiếng lại", "volume", {"delta": -3}), ("to hết cỡ", "volume", {"level": 15}),
    # media
    ("dừng nhạc", "media", {"key": "pause"}), ("tạm dừng", "media", {"key": "pause"}),
    ("phát nhạc tiếp", "media", {"key": "play"}), ("bài tiếp theo", "media", {"key": "next"}),
    ("chuyển bài", "media", {"key": "next"}), ("quay lại bài trước", "media", {"key": "previous"}),
    ("bật nhạc lên", "media", {"key": "play"}),
    # timers / alarms / reminders
    ("hẹn giờ năm phút", "set_timer", {"seconds": 300}), ("hẹn cho tao mười lăm phút nha", "set_timer", {"seconds": 900}),
    ("đếm ngược ba mươi giây", "set_timer", {"seconds": 30}), ("hẹn giờ một tiếng rưỡi", "set_timer", {"seconds": 5400}),
    ("bấm giờ ba phút luộc trứng", "set_timer", {"seconds": 180}), ("hẹn giờ 2 phút", "set_timer", {"seconds": 120}),
    ("báo thức sáu giờ sáng", "set_alarm", {"hour": 6, "minute": 0}), ("đặt báo thức năm giờ rưỡi", "set_alarm", {"hour": 5, "minute": 30}),
    ("gọi tao dậy lúc bảy giờ", "set_alarm", {"hour": 7}), ("báo thức chín giờ tối", "set_alarm", {"hour": 21}),
    ("đánh thức tao tám giờ mười lăm", "set_alarm", {"hour": 8, "minute": 15}),
    ("nhắc tao nộp bài lúc tám giờ tối", "set_alarm", {"hour": 20, "message": "nộp bài"}),
    ("mười phút nữa nhắc tao tắt bếp", "set_timer", {"seconds": 600, "message": "tắt bếp"}),
    ("nhắc tao uống nước sau hai mươi phút", "set_timer", {"seconds": 1200, "message": "uống nước"}),
    ("xem báo thức", "show_alarms", {}), ("hủy hẹn giờ", "show_timers", {}),
    # time, date, battery
    ("mấy giờ rồi", "time", {}), ("chừ mấy giờ rồi mi", "time", {}), ("bây giờ là mấy giờ", "time", {}),
    ("hôm nay thứ mấy", "date", {}), ("hôm nay ngày bao nhiêu", "date", {}),
    ("mai là thứ mấy", "date", {"offset": 1}), ("hôm qua ngày mấy", "date", {"offset": -1}),
    ("còn bao nhiêu ngày nữa đến tết", "countdown", {"event": "tet"}),
    ("bao lâu nữa đến noel", "countdown", {"event": "noel"}),
    ("pin còn bao nhiêu", "battery", {}), ("pin còn nhiều không mày", "battery", {}),
    # arithmetic
    ("ba cộng năm bằng mấy", "say", {"text": "8"}), ("mười hai nhân bảy", "say", {"text": "84"}),
    ("100 chia 4", "say", {"text": "25"}), ("hai trăm trừ năm mươi", "say", {"text": "150"}),
    ("mười lăm phần trăm của hai trăm", "say", {"text": "30"}), ("hai mũ mười", "say", {"text": "1024"}),
    ("một nghìn hai trăm cộng ba trăm", "say", {"text": "1500"}),
    # camera, settings, maps, youtube
    ("chụp cho tao cái ảnh", "intent", {"what": "camera"}), ("mở máy ảnh lên", "intent", {"what": "camera"}),
    ("quay video", "intent", {"what": "video"}), ("bật bluetooth", "intent", {"what": "bluetooth"}),
    ("mở cài đặt wifi", "intent", {"what": "wifi_settings"}), ("chỉnh độ sáng màn hình", "intent", {"what": "display"}),
    ("chỉ đường đến hồ gươm", "intent", {"what": "navigate", "query": "hồ gươm"}),
    ("đường đi tới sân bay", "intent", {"what": "navigate", "query": "sân bay"}),
    ("tìm quán phở gần đây", "intent", {"what": "map_search", "query": "quán phở"}),
    ("mở youtube tìm sơn tùng", "intent", {"what": "youtube", "query": "sơn tùng"}),
    ("bật bài hơn cả yêu trên youtube", "intent", {"what": "youtube", "query": "hơn cả yêu"}),
    ("xem video nấu phở trên youtube", "intent", {"what": "youtube", "query": "nấu phở"}),
    # opening apps
    ("mở youtube", "open_app", {"name": "youtube"}), ("mở giùm cái tiktok", "open_app", {"name": "tiktok"}),
    ("vào zalo xem có ai nhắn không", "open_app", {"name": "zalo"}), ("mở spotify lên coi", "open_app", {"name": "spotify"}),
    # messaging
    ("nhắn mẹ trên zalo là tối con về muộn", "share_message", {"app": "zalo", "text": "tối con về muộn"}),
    ("zalo cho anh tuấn là chút nữa gọi lại", "share_message", {"app": "zalo", "text": "chút nữa gọi lại"}),
    ("gửi messenger cho chị hoa là mai gặp nhé", "share_message", {"app": "messenger", "text": "mai gặp nhé"}),
    ("nhắn mạ là tối ni con về trễ", "share_message", {"text": "tối ni con về trễ"}),
    # notes
    ("ghi chú mua sữa và trứng", "note_add", {"text": "mua sữa và trứng"}),
    ("ghi lại giúp tao là mai nộp báo cáo", "note_add", {"text": "mai nộp báo cáo"}),
    ("đọc ghi chú", "note_read", {}), ("tao đã ghi chú gì", "note_read", {}),
    # web lookups
    ("tra giúp tao thời tiết hà nội", "web_search", {}), ("thời tiết hôm nay thế nào", "web_search", {}),
    ("tìm trên mạng giá xăng hôm nay", "web_search", {}), ("giá vàng hôm nay bao nhiêu", "web_search", {}),
    # small talk
    ("tung đồng xu", "say", {}), ("chọn một số từ một đến mười", "say", {}), ("đổ xúc xắc", "say", {}),
    ("chào mày", "say", {}), ("cảm ơn nhé", "end", {}), ("mày tên là gì", "say", {}),
    ("mày làm được những gì", "say", {}), ("nói lại đi", "say", {}),
    # sentences written after the rules, to check the router is not just memorising
    ("nửa tiếng nữa gọi tao dậy", "set_timer", {"seconds": 1800}), ("bao nhiêu độ ngoài trời", "web_search", {}),
    ("tính giúp tao hai mươi nhân ba mươi", "say", {"text": "600"}), ("phát bài lạc trôi", "intent", {"what": "youtube"}),
    ("mở nhạc sơn tùng trên youtube", "intent", {"what": "youtube"}), ("bật nhạc to lên", "volume", {"delta": 3}),
    ("chỉ đường về nhà", "intent", {"what": "navigate", "query": "home"}), ("nhỏ thôi", "volume", {"delta": -3}),
    ("quán cà phê gần nhất ở đâu", "intent", {"what": "map_search", "query": "quán cà phê"}),
    ("mi nhắn mạ là con về rồi", "share_message", {"text": "con về rồi"}), ("mạ có nhắn chi không", "notifications", {}),
    ("từ đây ra huế mất bao lâu", "intent", {"what": "navigate"}), ("nói chậm thôi", "speech", {"rate": 0.85}),
    ("nhắn mẹ trên zalo là con tắt đèn rồi", "share_message", {"app": "zalo", "text": "con tắt đèn rồi"}),
    ("đặt báo thức sáu giờ kém mười lăm", "set_alarm", {"hour": 5, "minute": 45}),
    ("tắt hết đi tao đi ngủ đây", "end", {}), ("kể chuyện cười đi", "say", {}),
    ("thôi", "end", {}), ("không cần nữa", "end", {}), ("ok vậy là được rồi", "end", {}),
]


def run(fast_route, verbose=True):
    ok = 0
    for text, tool, args in CASES:
        r = fast_route(text)
        good = r is not None and r[0] == tool and all(
            (str(r[1].get(k, "")).lower() == str(v).lower()) if k != "text" or tool != "say"
            else str(v) in str(r[1].get("text", "")) for k, v in args.items())
        ok += good
        if not good and verbose:
            print(f"  FAIL {text!r:45} -> {r}   (expected {tool} {args})")
    print(f"Passed {ok}/{len(CASES)} ({100 * ok / len(CASES):.0f}%)")
    return ok


if __name__ == "__main__":
    sys.argv = ["x", "--serve"]
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "vivi.py"), encoding="utf-8").read()
    g = {}
    exec(src.split("\nif __name__")[0], g)
    run(g["fast_route"])
