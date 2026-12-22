"""Same-origin delivery for FileBrowser originals and generated versions."""
import logging
import mimetypes
from pathlib import PurePosixPath

from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import SuspiciousFileOperation
from django.http import FileResponse, Http404, JsonResponse
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_safe, require_POST
from filebrowser.sites import site

logger = logging.getLogger(__name__)


@csrf_exempt
@staff_member_required
@require_POST
def upload_file(request):
    # The packaged JS passes Django's token as a query parameter.
    request.META.setdefault("HTTP_X_CSRFTOKEN", request.GET.get("csrf_token", ""))
    return _store(request)


@csrf_protect
def _store(request):
    # Keep the pinned uploader's filename conversion, signals and JSON protocol.
    folder = request.GET.get("folder", "")
    if "_versions" in folder.split("/") or ".." in folder.split("/") or folder.startswith("/") or "\\" in folder:
        return JsonResponse({"success": False, "error": "Choose a valid upload folder."})
    try:
        return site._upload_file(request)
    except (OSError, SuspiciousFileOperation):
        logger.exception("FileBrowser upload failed")
        return JsonResponse({"success": False, "error": "Upload failed. The file could not be saved. Please retry."})


@require_safe
def serve_upload(request, name):
    if "\\" in name or any(p in ("", ".", "..") for p in name.split("/")):
        raise Http404
    try:
        source = site.storage.open("uploads/" + name, "rb")
    except (FileNotFoundError, IsADirectoryError, SuspiciousFileOperation):
        raise Http404
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    response = FileResponse(source, content_type=mime, filename=PurePosixPath(name).name,
                            as_attachment=mime in ("text/html", "image/svg+xml", "application/xhtml+xml"))
    response["Cache-Control"] = "no-cache, must-revalidate"
    response["X-Content-Type-Options"] = "nosniff"
    return response
