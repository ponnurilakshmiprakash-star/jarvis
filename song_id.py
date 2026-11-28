"""'What song is this?': listens for about 10 seconds to whatever the laptop is playing (or, if nothing is playing,
to the microphone) and identifies it with Shazam. Only an audio fingerprint is sent, made on this laptop by
shazamio; the recording itself never leaves it."""
from __future__ import annotations

import asyncio

import audio_capture
from settings import env, log

SECONDS = float(env("JARVIS_SONG_SECONDS", "10"))


async def _shazam(wav: bytes) -> dict:
    from shazamio import Shazam
    from shazamio.client import HTTPClient
    region = (env("JARVIS_LANGUAGE", "en-IN").split("-") + ["US"])[1].upper()
    async with HTTPClient() as client:
        return await Shazam(language="en-US", endpoint_country=region, http_client=client).recognize(wav)


def _identify(samples) -> dict | None:
    result = asyncio.run(_shazam(audio_capture.wav_bytes(samples)))
    return result.get("track") if isinstance(result, dict) else None


def recognize() -> str:
    try:
        samples, cap = audio_capture.record(SECONDS, "system")
        source = "playing on the laptop"
        if not cap.system_heard:  # nothing playing on the laptop: listen to the room
            samples, cap = audio_capture.record(SECONDS, "mic")
            source = "heard through the microphone"
    except Exception as e:
        log.warning("song id: couldn't record: %s", e)
        return f"Couldn't listen: {e}"
    if len(samples) == 0 or abs(samples).max() < 200:
        return "I couldn't hear any music, neither playing on the laptop nor through the microphone."
    try:
        track = _identify(samples)
    except Exception as e:
        log.warning("song id: Shazam failed: %s", e)
        return f"Couldn't reach the song-recognition service ({type(e).__name__})."
    if not track:
        return f"I listened to the music {source} but couldn't identify it. Try again during a clearer part."
    info = {"title": track.get("title", ""), "artist": track.get("subtitle", "")}
    for section in track.get("sections") or []:
        for item in section.get("metadata") or []:
            if item.get("title") in ("Album", "Released", "Label"):
                info[item["title"].lower()] = item.get("text", "")
    genre = (track.get("genres") or {}).get("primary")
    if genre:
        info["genre"] = genre
    if track.get("url"):
        info["link"] = track["url"]
    details = ", ".join(f"{k}: {v}" for k, v in info.items() if v)
    return f"Identified the song {source}: {details}"
