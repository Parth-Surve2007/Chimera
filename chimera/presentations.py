"""Small, editable PowerPoint decks built from explicit workspace recipes."""
from __future__ import annotations

import hashlib
import json
from io import BytesIO
from pathlib import Path

from .action_verification import ActionVerifier

MAX_OUTPUT = 16_000_000
WIDTH, HEIGHT = 12_192_000, 6_858_000  # widescreen EMUs
NAVY, TEAL, INK, PAPER = "10283E", "04766F", "162F43", "F4F7FA"


def _text(value, limit):
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or len(value) > limit or not value.isprintable()):
        raise ValueError(f"Expected 1 to {limit} printable characters without surrounding whitespace")
    return value


def _picture(root, spec):
    from PIL import Image
    if not isinstance(spec, dict) or set(spec) != {"path", "sha256"}:
        raise ValueError("image requires path and sha256 from workspace.inspect_file")
    path = ActionVerifier._safe_location(root, spec["path"])
    if not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
        raise ValueError("Use a workspace PNG or JPEG file")
    with path.open("rb") as stream:
        raw = stream.read(3_000_001)
    if len(raw) > 3_000_000 or hashlib.sha256(raw).hexdigest() != spec["sha256"]:
        raise ValueError("Image exceeds 3 MB or changed since inspection")
    try:
        with Image.open(BytesIO(raw)) as photo:
            if (photo.format not in {"JPEG", "PNG"} or photo.width * photo.height > 8_000_000
                    or getattr(photo, "is_animated", False)):
                raise ValueError("Expected a single PNG or JPEG of at most 8 megapixels")
            photo.load()
            return raw, photo.width, photo.height
    except Exception as exc:
        raise ValueError("Could not decode a supported presentation image") from exc


def validate_deck(root: Path, recipe_json):
    if not isinstance(recipe_json, str) or len(recipe_json.encode()) > 48_000:
        raise ValueError("Expected a presentation JSON string up to 48 KB")
    try:
        recipe = json.loads(recipe_json)
    except (RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid presentation JSON") from exc
    if not isinstance(recipe, dict) or set(recipe) - {"title", "subtitle", "slides"}:
        raise ValueError("Provide title, optional subtitle and slides")
    _text(recipe.get("title"), 60)
    if "subtitle" in recipe:
        _text(recipe["subtitle"], 90)
    slides = recipe.get("slides")
    if not isinstance(slides, list) or not 1 <= len(slides) <= 15:
        raise ValueError("Provide 1 to 15 content slides after the automatic cover")
    pictures = {}
    for i, slide in enumerate(slides):
        if not isinstance(slide, dict) or set(slide) - {"title", "points", "image", "bars"}:
            raise ValueError("Unsupported slide fields")
        _text(slide.get("title"), 60)
        if "bars" in slide:
            bars = slide["bars"]
            if set(slide) != {"title", "bars"} or not isinstance(bars, list) or not 2 <= len(bars) <= 5:
                raise ValueError("Comparison slides require just title and 2-5 bars")
            for item in bars:
                if not isinstance(item, list) or len(item) != 2:
                    raise ValueError("Each bar must be [label, number]")
                _text(item[0], 24)
                if type(item[1]) not in (int, float) or not 0 <= item[1] <= 1e9 or len(str(item[1])) > 12:
                    raise ValueError("Bar values must be nonnegative numbers up to 1 billion and 12 characters")
            if not any(item[1] for item in bars):
                raise ValueError("At least one bar must have a positive value")
            continue
        points = slide.get("points")
        if not isinstance(points, list) or not 1 <= len(points) <= (3 if "image" in slide else 4):
            raise ValueError("Provide 1-4 points or 1-3 alongside an image")
        for point in points:
            _text(point, 65 if "image" in slide else 100)
        if "image" in slide:
            pictures[i] = _picture(root, slide["image"])
            if sum(len(value[0]) for value in pictures.values()) > 12_000_000:
                raise ValueError("Total presentation images exceed 12 MB")
    return recipe, pictures


def _scale(value, columns, maximum, minimum=14):
    return max(minimum, min(maximum, int(maximum * columns / max(1, len(value)))))


def build_deck(recipe, pictures):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
    from pptx.util import Inches, Pt

    deck = Presentation()
    deck.slide_width, deck.slide_height = WIDTH, HEIGHT
    deck.core_properties.title = recipe["title"]
    deck.core_properties.author = "Chimera"
    rgb = RGBColor.from_string

    def page(color):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = rgb(color)
        return slide

    def rect(x, y, w, h, color):
        shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *map(Inches, (x, y, w, h)))
        shape.fill.solid()
        shape.fill.fore_color.rgb = rgb(color)
        shape.line.fill.background()
        shape.shadow.inherit = False

    def label(text, x, y, w, h, size, color, bold=False):
        shape = slide.shapes.add_textbox(*map(Inches, (x, y, w, h)))
        frame = shape.text_frame
        frame.word_wrap = True
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        run = frame.paragraphs[0].add_run()
        run.text = text
        run.font.name = "Aptos"
        run.font.size, run.font.bold = Pt(size), bold
        run.font.color.rgb = rgb(color)

    slide = page(NAVY)
    rect(0.88, 1.02, 1.2, 0.09, "59DAB7")
    label(recipe["title"], 0.85, 1.8, 11.5, 2.3,
          _scale(recipe["title"], 31, 50, 30), "FFFFFF", True)
    if "subtitle" in recipe:
        label(recipe["subtitle"], 0.88, 4.35, 11.25, 1.35, 22, "BDDAE2")
    for i, spec in enumerate(recipe["slides"]):
        slide = page(PAPER)
        label(spec["title"], 0.74, 0.38, 11.85, 1.0, _scale(spec["title"], 39, 33, 20), NAVY, True)
        rect(0.76, 1.58, 11.8, 0.025, "BCD2D9")
        label(f"{i + 2:02d}", 11.99, 6.92, 0.6, 0.3, 12, TEAL, True)
        if "bars" in spec:
            peak = max(value for _, value in spec["bars"])
            slot = 4.65 / len(spec["bars"])
            for j, (name, value) in enumerate(spec["bars"]):
                mid = 1.94 + (j + 0.5) * slot
                label(name, 0.76, mid - 0.38, 3.1, 0.76, _scale(name, 17, 18), INK)
                rect(4.05, mid - 0.18, 6.65, 0.36, "D9E5EA")
                if value:
                    rect(4.05, mid - 0.18, max(0.00001, 6.65 * value / peak), 0.36, TEAL)
                label(str(value), 10.9, mid - 0.32, 1.85, 0.64, _scale(str(value), 8, 18), INK, True)
            continue
        if i in pictures:
            raw, width, height = pictures[i]
            scale = min(6.0 / width, 4.7 / height)
            w, h = width * scale, height * scale
            slide.shapes.add_picture(BytesIO(raw), *map(Inches, (9.55 - w / 2, 4.25 - h / 2, w, h)))
        slot = 4.8 / len(spec["points"])
        for j, point in enumerate(spec["points"]):
            mid = 1.88 + (j + 0.5) * slot
            label(f"{j + 1:02d}", 0.76, mid - 0.22, 0.52, 0.44, 15, TEAL, True)
            label(point, 1.5, mid - slot * 0.46, 4.7 if i in pictures else 10.85,
                  slot * 0.92, _scale(point, 40 if i in pictures else 75, 21, 16), INK)
    output = BytesIO()
    deck.save(output)
    return output.getvalue()


def _expected_text(recipe, index):
    if index == 0:
        return [recipe["title"]] + ([recipe["subtitle"]] if "subtitle" in recipe else [])
    slide = recipe["slides"][index - 1]
    values = [slide["title"], f"{index + 1:02d}"]
    if "bars" in slide:
        for name, value in slide["bars"]:
            values.extend([name, str(value)])
    else:
        for number, point in enumerate(slide["points"], 1):
            values.extend([f"{number:02d}", point])
    return values


def inspect_deck(raw, recipe):
    """Reopen the serialized deck and check the actual slide order and objects."""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.util import Inches

    if len(raw) > MAX_OUTPUT:
        raise ValueError("Presentation exceeds 16 MB")
    try:
        deck = Presentation(BytesIO(raw))
        if ((deck.slide_width, deck.slide_height) != (WIDTH, HEIGHT)
                or deck.core_properties.title != recipe["title"]
                or len(deck.slides) != len(recipe["slides"]) + 1):
            raise ValueError("Unexpected presentation dimensions, title or slide count")
        images = []
        for index, slide in enumerate(deck.slides):
            spec = recipe["slides"][index - 1] if index else {}
            text, photos, bars = [], [], []
            for shape in slide.shapes:
                if (min(shape.left, shape.top) < 0 or min(shape.width, shape.height) <= 0
                        or shape.left + shape.width > WIDTH or shape.top + shape.height > HEIGHT):
                    raise ValueError("Shape outside the slide")
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    photos.append(hashlib.sha256(shape.image.blob).hexdigest())
                elif shape.shape_type == MSO_SHAPE_TYPE.TEXT_BOX:
                    text.append(shape.text)
                elif shape.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE:
                    if str(shape.fill.fore_color.rgb) == TEAL:
                        bars.append(shape.width)
                else:
                    raise ValueError("Unexpected slide object")
            expected_images = [spec["image"]["sha256"]] if "image" in spec else []
            if text != _expected_text(recipe, index) or photos != expected_images:
                raise ValueError(f"Text or image mismatch on slide {index + 1}")
            images.extend(photos)
            values = [v for _, v in spec.get("bars", []) if v]
            expected = [Inches(max(0.00001, 6.65 * v / max(values))) for v in values]
            if bars != expected:
                raise ValueError(f"Bar widths differ on slide {index + 1}")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Could not reopen presentation") from exc
    return {"format": "pptx", "slides": len(deck.slides), "image_sha256": images,
            "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def read_back(root, target, arguments, data):
    if target.suffix.lower() != ".pptx" or not target.is_file():
        raise ValueError("Expected a saved .pptx file")
    with target.open("rb") as stream:
        raw = stream.read(MAX_OUTPUT + 1)
    if len(raw) > MAX_OUTPUT or hashlib.sha256(raw).hexdigest() != data.get("sha256"):
        raise ValueError("Presentation changed after creation")
    recipe, _ = validate_deck(root, arguments.get("recipe_json"))
    evidence = inspect_deck(raw, recipe)
    if any(data.get(k) != v for k, v in evidence.items()):
        raise ValueError("Presentation evidence mismatch")
    return evidence
