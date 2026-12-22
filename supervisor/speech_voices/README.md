# ZONOS voices SHAFT adds

`speech.Zonos` copies these beside ZONOS's own voices when it starts the engine. Each voice is a reference clip with
its reference codes (`.codes.npy`) and speaker embedding (`.embedding.npy`), made once with the `encode` and `embed`
commands of `zonos3_mlx.tools`.

- **Giovanni** (Italian): the clip is generated speech, made with Pocket TTS (Kyutai, weights CC BY 4.0) and its stock
  voice `giovanni`, which comes from Mozilla Common Voice (CC0). It lets the same voice express emotion.
