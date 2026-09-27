"""File helpers shared by parsers and thumbnailers."""

import logging
import os
import string
import textwrap
import typing
from typing import Union

from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

# Printable characters by byte value, used by ``is_plaintext_content``.
PRINTABLE_BYTES = set(
    bytes(
        string.ascii_letters + string.digits + string.punctuation + " \t\n\r", "ascii"
    )
)


def is_plaintext_content(
    content: Union[str, bytes], sample_size: int = 1024, threshold: float = 0.8
) -> bool:
    """
    Check if the given content is plaintext.

    Args:
        content (Union[str, bytes]): The content to check. Can be a file path, bytes, or string.
        sample_size (int): The number of bytes to sample for the check.
        threshold (float): The threshold ratio of printable characters to consider as plaintext.

    Returns:
        bool: True if the content is plaintext, False otherwise.

    Raises:
        FileNotFoundError: If the provided content is a non-existent file path.
    """
    if isinstance(content, str):
        if not os.path.exists(content):
            raise FileNotFoundError(f"File not found: {content}")
        try:
            with open(content, "rb") as f:
                sample = f.read(sample_size)
        except OSError:  # pragma: no cover -- defensive; requires I/O failure
            # Handle potential errors during file read more gracefully
            logger.error("Error reading file %s", content, exc_info=True)
            return False
    elif isinstance(content, bytes):
        sample = content[:sample_size]
    else:
        # Handle unexpected content types
        return False

    if not sample:
        return False  # Empty content is not considered plaintext

    # Use the explicit byte set for checking
    printable_count = sum(1 for byte in sample if byte in PRINTABLE_BYTES)

    # Avoid division by zero if sample somehow became empty after checks
    sample_len = len(sample)
    if sample_len == 0:
        return False  # Treat genuinely empty sample as not plaintext

    printable_ratio = printable_count / sample_len

    return printable_ratio >= threshold


def create_text_thumbnail(
    text: str,
    width: int = 300,
    height: int = 300,
    font_size: int = 12,
    margin: int = 20,
    line_spacing: int = 4,
) -> Image.Image:
    """
    Create a thumbnail image from the given text.

    Args:
        text (str): The text to render in the thumbnail.
        width (int): The width of the thumbnail image.
        height (int): The height of the thumbnail image.
        font_size (int): The font size to use for the text.
        margin (int): The margin around the text.
        line_spacing (int): The spacing between lines of text.

    Returns:
        Image.Image: A PIL Image object containing the rendered text thumbnail.
    """
    logger.debug(f"Creating text thumbnail with dimensions {width}x{height}")

    # Create a new white image
    img = Image.new("RGB", (width, height), color="white")
    draw = ImageDraw.Draw(img)

    # Load a font
    font: typing.Union[ImageFont.FreeTypeFont, ImageFont.ImageFont]
    try:
        font = ImageFont.truetype("arial.ttf", font_size)
        logger.debug("Using Arial font")
    except OSError:
        font = ImageFont.load_default()
        logger.debug("Using default font")

    # Calculate the maximum width of text
    max_width = width - 2 * margin

    # Wrap the text
    lines = textwrap.wrap(text, width=max_width // (font_size // 2))
    logger.debug(f"Text wrapped into {len(lines)} lines")

    # Draw the text
    y_text = margin
    for line in lines:
        draw.text((margin, y_text), line, font=font, fill="black")
        y_text += font_size + line_spacing

        # Stop if we've reached the bottom of the image
        if y_text > height - margin:
            logger.debug("Reached bottom of image, truncating text")
            break

    # Add some lines to simulate ruled paper
    for i in range(margin, height - margin, font_size + line_spacing):
        draw.line([(margin, i), (width - margin, i)], fill="lightblue", width=1)

    logger.debug("Text thumbnail created successfully")
    return img
