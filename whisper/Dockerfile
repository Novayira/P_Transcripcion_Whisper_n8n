# Use a base image with Python and common dependencies
FROM python:3.10-slim

# Speech to text with faster-whisper (Whisper models on CTranslate2, 8-bit on the CPU).
# It decodes audio and video with PyAV, which brings its own FFmpeg: no PyTorch, no system FFmpeg needed.
RUN pip install --no-cache-dir "faster-whisper==1.2.1" "fastapi[all]==0.159.1" "uvicorn==0.54.0"

# Word (.docx) export for the web interface
RUN pip install "python-docx==1.1.2"

# Telling apart who speaks (optional when uploading): sherpa-onnx and two small models (~45 MB), downloaded here,
# when the image is built, so the service never needs the Internet for it
RUN pip install --no-cache-dir "sherpa-onnx==2.0.4" \
 && python -c "import tarfile, urllib.request as u; \
r = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/'; \
u.urlretrieve(r + 'speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2', '/tmp/seg.tar.bz2'); \
tarfile.open('/tmp/seg.tar.bz2').extractall('/opt/voces'); \
u.urlretrieve(r + 'speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx', \
'/opt/voces/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx')" \
 && rm /tmp/seg.tar.bz2

# Copy the application code
COPY ./app /app

# Set the working directory
WORKDIR /app

# Expose the port the app will run on
EXPOSE 9000

# Command to run the web service
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "9000"]