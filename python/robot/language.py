"""Map whisper's detected language to the voice NAOqi can actually speak.

whisper reports language names such as "english" or "polish"; NAOqi's
ALTextToSpeech wants "English" or "Polish". A voice that does not exist on the
robot would make it read one language with another language's accent, so an
unknown language falls back to a configured default and is logged instead.
"""

import logging

logger = logging.getLogger(__name__)

# whisper's language name -> NAOqi voice name, for the voices a NAO V6 usually
# ships with, plus Polish, which was uploaded separately. Anything else needs a
# language pack uploaded through the cloud, so it is not mapped at all: the
# availability check in Robot.speak then falls back to the default voice.
NAOQI_VOICES: dict[str, str] = {
    "chinese": "Chinese",
    "danish": "Danish",
    "dutch": "Dutch",
    "english": "English",
    "finnish": "Finnish",
    "french": "French",
    "german": "German",
    "italian": "Italian",
    "japanese": "Japanese",
    "korean": "Korean",
    "polish": "Polish",
    "portuguese": "Portuguese",
    "russian": "Russian",
    "spanish": "Spanish",
    "swedish": "Swedish",
}

# Scripts that must not appear in a Latin-script answer. Detected collapse of
# the model into Chinese or Russian mid-sentence, which a Polish TTS then read
# out as nonsense.
NON_LATIN_RANGES: tuple[tuple[int, int], ...] = (
    (0x4E00, 0x9FFF),    # CJK Unified Ideographs
    (0x3040, 0x30FF),    # Hiragana + Katakana
    (0xAC00, 0xD7AF),    # Hangul syllables
    (0x0400, 0x04FF),    # Cyrillic
)

# Languages written in a non-Latin script, where those characters are expected.
NON_LATIN_LANGUAGES: frozenset[str] = frozenset(
    {"chinese", "japanese", "korean", "russian", "ukrainian", "arabic", "hebrew"}
)


def tts_language(asr_language: str, default: str = "Polish") -> str:
    """Resolve an ASR language to a NAOqi TTS language name.

    Args:
        asr_language: Language reported by whisper, lowercase, or empty.
        default: Voice to use when the language is unknown or unsupported.

    Returns:
        A language name accepted by ALTextToSpeech.setLanguage.
    """
    if not asr_language:
        return default
    voice = NAOQI_VOICES.get(asr_language.lower())
    if voice is None:
        logger.warning(
            "No NAOqi voice for language %r; using %s instead", asr_language, default
        )
        return default
    return voice


def has_foreign_script(text: str, language: str) -> bool:
    """Report whether text contains script that does not belong to the language.

    Args:
        text: Text to check.
        language: The language the text is supposed to be in.

    Returns:
        True when the text contains CJK, Hangul or Cyrillic characters in an
        answer that should be in a Latin-script language.
    """
    if not text or not language or language.lower() in NON_LATIN_LANGUAGES:
        return False
    return any(
        start <= ord(char) <= end
        for char in text
        for start, end in NON_LATIN_RANGES
    )