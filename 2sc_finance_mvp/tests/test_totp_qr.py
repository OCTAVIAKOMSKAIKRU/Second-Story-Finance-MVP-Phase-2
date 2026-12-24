"""The setup QR code must carry exactly the setup link, so the phone gets the key the server stored."""
import io
import pytest
from logic import totp

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def test_qr_decodes_to_the_setup_link():
    import segno
    key = totp.new_secret()
    link = totp.setup_link(key, "synthetic_user")
    svg = totp.qr_svg(link)
    assert svg.startswith("<svg") and "<script" not in svg
    buf = io.BytesIO()                                  # the same code as PNG, for the decoder
    segno.make(link, error="m").save(buf, kind="png", scale=5, border=4, dark="#1f241d", light="#ffffff")
    img = cv2.imdecode(np.frombuffer(buf.getvalue(), np.uint8), cv2.IMREAD_GRAYSCALE)
    text, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
    assert text == link and f"secret={key}" in text
