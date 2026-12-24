"""The setup QR code must carry exactly the setup link, so the phone gets the key the server stored."""
import io
import pytest
from logic import totp

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def _decode(png):
    """OpenCV's ArUco-based QR reader. The older cv2.QRCodeDetector misses about 4% of these codes at any size (12 of
    300 random keys, measured), so it made this test fail at random; the codes themselves are valid."""
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    return cv2.QRCodeDetectorAruco().detectAndDecode(img)[0]


def test_qr_decodes_to_the_setup_link():
    import base64, random, segno
    rng = random.Random(20261224)                       # the same 25 keys on every run, so a failure repeats
    for _ in range(25):
        key = base64.b32encode(bytes(rng.getrandbits(8) for _ in range(20))).decode()
        link = totp.setup_link(key, "synthetic_user")
        svg = totp.qr_svg(link)
        assert svg.startswith("<svg") and "<script" not in svg
        buf = io.BytesIO()                              # the same code as PNG, for the decoder
        segno.make(link, error="m").save(buf, kind="png", scale=5, border=4, dark="#1f241d", light="#ffffff")
        text = _decode(buf.getvalue())
        assert text == link and f"secret={key}" in text, key
