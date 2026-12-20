"""Plugin audio di prova (caricato da AUDIO_PLUGINS nei test): locale, senza rete."""
from app.services.audio import Speech, Transcription


class EchoProvider:
    name = "echo"
    cloud = False
    supports_stt = True
    supports_tts = True

    async def transcribe(self, audio, filename, content_type, language):
        return Transcription(text=f"{len(audio)} byte da {filename}", provider=self.name, language=language, duration_s=1.5)

    async def synthesize(self, text, voice, fmt, language):
        return Speech(audio=f"{voice}:{fmt}:{text}".encode(), content_type="audio/mpeg", provider=self.name)


class SttOnly(EchoProvider):
    name = "solo-stt"
    supports_tts = False


def factory(settings):
    return [EchoProvider(), SttOnly()]


def broken(settings):
    raise RuntimeError("scheda audio assente")


def bad_shape(settings):
    class NoMethods:
        name = "storto"
        cloud = False
        supports_stt = True
        supports_tts = True
    return NoMethods()


def duplicate(settings):
    return EchoProvider()
