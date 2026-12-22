import sys
import os
from dotenv import load_dotenv

backend_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(backend_dir)
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

# Load GEMINI_API_KEY / DATABASE_URL from .env if present
load_dotenv(os.path.join(project_root, ".env"))
load_dotenv(os.path.join(backend_dir, ".env"))



from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from app.routers import transit, routing, ai_assistant, tracking

app = FastAPI(
    title="smartRoute MaaS API",
    description="AI-Enabled Multimodal Mobility as a Service Platform for Greater Kochi Transit",
    version="1.0.0"
)

# Enable CORS for React Frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include Routers
app.include_router(transit.router)
app.include_router(routing.router)
app.include_router(ai_assistant.router)
app.include_router(tracking.router)

# Mount Frontend
frontend_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend")
if os.path.exists(frontend_dir):
    app.mount("/static", StaticFiles(directory=frontend_dir), name="static")

@app.get("/")
def read_root():
    index_file = os.path.join(frontend_dir, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return {
        "status": "online",
        "platform": "smartRoute AI-Enabled Multimodal MaaS",
        "docs_url": "/docs"
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
