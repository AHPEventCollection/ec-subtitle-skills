"""Use the same loaded separator for the required sample and the complete track."""
import os
import sys
import uuid
import wave
from pathlib import Path


def separate_pair(model, sample, full, sample_out, full_out, autocast):
    from audio_separator.separator import Separator

    separator = Separator(model_file_dir=str(model.parent), output_dir=str(full_out.parent),
                          output_format="WAV", output_single_stem="Vocals", use_autocast=autocast)
    separator.load_model(model_filename=model.name)
    for source, target in ((sample, sample_out), (full, full_out)):
        token = "vocals-" + uuid.uuid4().hex
        pending = full_out.parent / (token + ".wav")
        separator.separate(str(source), custom_output_names={"Vocals": token})
        with wave.open(str(source)) as original, wave.open(str(pending)) as vocals:
            if not vocals.getnframes() or abs(vocals.getnframes()/vocals.getframerate()
                    - original.getnframes()/original.getframerate()) > .25:
                raise ValueError("分离人声与输入时长不符")
        os.replace(pending, target)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--pair"]:
        separate_pair(*map(Path, sys.argv[2:7]), autocast=sys.argv[7] == "1")
    else:
        from audio_separator.utils.cli import main
        main()
