# Use a base image with Python and common dependencies
FROM python:3.10-slim

# Install FFmpeg AND Git
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg git

# Install CPU-only PyTorch first so whisper doesn't pull the multi-GB CUDA build
RUN pip install --upgrade pip && \
    pip install torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu

# Install Python dependencies for a Whisper web service (versions pinned to the tested build)
RUN pip install "fastapi[all]==0.159.1" "uvicorn==0.54.0" \
    "git+https://github.com/openai/whisper.git@86098128c0b4f24f0e2aa2994de830614b474227"

# Word (.docx) export for the web interface
RUN pip install "python-docx==1.1.2"

# Copy the application code
COPY ./app /app

# Set the working directory
WORKDIR /app

# Expose the port the app will run on
EXPOSE 9000

# Command to run the web service
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "9000"]