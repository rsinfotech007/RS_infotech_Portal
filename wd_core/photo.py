"""Face crop from Aadhaar / PAN images. Uses OpenCV's built-in face detector."""
import cv2


def blur_score(img):
    return cv2.Laplacian(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()


def crop_face(img, margin=0.5, min_blur=15.0):
    """Returns (crop, message). crop is None when zero or many faces or too blurry."""
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    faces = cascade.detectMultiScale(g, 1.1, 5, minSize=(40, 40))
    if len(faces) == 0:
        return None, "no face found"
    if len(faces) > 1:
        return None, "more than one face found"
    x, y, w, h = faces[0]
    mx, my = int(w * margin), int(h * margin)
    H, W = img.shape[:2]
    crop = img[max(0, y - my):min(H, y + h + my), max(0, x - mx):min(W, x + w + mx)]
    if blur_score(crop) < min_blur:
        return None, "face too blurry"
    return crop, "ok"
