"""Django FileBrowser 4.0.2 support for django-storages' boto3 backend."""
from contextvars import ContextVar
from posixpath import join
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.storage import Storage
from django.core.signals import request_finished
from storages.backends.s3boto3 import S3Boto3Storage, S3Boto3StorageFile


class FileBrowserS3Storage(S3Boto3Storage):
    """Write only to location. Optionally merge an existing, read-only library."""

    def __init__(self, *, read_only_location=None, **options):
        super().__init__(**options)
        self.roots = [self.location]
        if read_only_location:
            self.roots.append(read_only_location)
        # FileBrowser sorts the entire library before pagination. Reuse metadata
        # from LIST for that request, never across workers or requests.
        self._listing = ContextVar("filebrowser_listing", default=None)
        request_finished.connect(self._reset)

    def _reset(self, **kwargs):
        self._listing.set(None)

    @staticmethod
    def path(name):
        # FileBrowser compares path() to get_available_name() for versions.
        # This is a logical name only. FILEBROWSER_DEFAULT_PERMISSIONS disables chmod.
        name = str(name).rstrip("/")
        if ("\\" in name or name.split("/")[0] != "uploads"
                or any(p in ("", ".", "..") for p in name.split("/"))):
            raise SuspiciousFileOperation("Invalid FileBrowser path")
        return name

    def url(self, name, **kwargs):
        return "/static/" + quote(self.path(name))

    @property
    def client(self):
        return self.connection.meta.client

    def _object(self, name):
        name = self.path(name)
        listing = self._listing.get()
        if listing and name in listing:
            return listing[name]
        # Scoped ListBucket permission can make HEAD return 403 on a miss.
        # Only fall through after a successful exact-key absence check.
        for root in self.roots:
            key = join(root, name)
            result = self.client.list_objects_v2(Bucket=self.bucket_name, Prefix=key, MaxKeys=1)
            for item in result.get("Contents", []):
                if item["Key"] == key:
                    return item
        raise FileNotFoundError(name)

    def isfile(self, name):
        try:
            self._object(name)
            return True
        except FileNotFoundError:
            return False
        except (BotoCoreError, ClientError) as error:
            raise OSError("Could not check object storage") from error

    def exists(self, name):
        # FileBrowser sorts files and directories together before applying
        # its exclusion filters. Virtual folders need a timestamp too.
        try:
            return self.isfile(name) or self.isdir(name)
        except (BotoCoreError, ClientError) as error:
            raise OSError("Could not check directory") from error

    def _first_child(self, name):
        for root in self.roots:
            listing = self.client.list_objects_v2(
                Bucket=self.bucket_name, Prefix=join(root, name) + "/", MaxKeys=1)
            if listing.get("Contents"):
                return listing["Contents"][0]
        return None

    def isdir(self, name):
        name = self.path(name)
        if name == "uploads":
            return True
        if name in (self._listing.get() or {}):
            return False
        return self._first_child(name) is not None

    def listdir(self, name):
        name = self.path(name)
        directories, files = set(), {}
        for root in self.roots:
            prefix = join(root, name) + "/"
            pages = self.client.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket_name, Prefix=prefix, Delimiter="/")
            for page in pages:
                directories.update(p["Prefix"][len(prefix):-1] for p in page.get("CommonPrefixes", []))
                for item in page.get("Contents", []):
                    filename = item["Key"][len(prefix):]
                    if filename:
                        files.setdefault(filename, item)
        self._listing.set({join(name, f): obj for f, obj in files.items()})
        if name == "uploads":
            directories.discard("_versions")
        return sorted(directories), sorted(files)

    def size(self, name):
        try:
            return self._object(name)["Size"]
        except FileNotFoundError:
            if self.isdir(name):
                return 0
            raise

    def get_modified_time(self, name):
        try:
            return self._object(name)["LastModified"]
        except FileNotFoundError:
            child = self._first_child(self.path(name))
            if not child:
                raise
            return child["LastModified"]

    def _open(self, name, mode="rb"):
        if mode not in ("r", "rb"):
            raise ValueError("Use save() to write uploads")
        return S3Boto3StorageFile(self._object(name)["Key"], mode, self)

    def get_available_name(self, name, max_length=None):
        name = self.path(name)
        if name.startswith("uploads/_versions/"):
            return name
        return Storage.get_available_name(self, name, max_length)

    def save(self, name, content, max_length=None):
        try:
            return super().save(name, content, max_length)
        except (BotoCoreError, ClientError) as error:
            raise OSError("Object storage rejected the upload") from error

    def _save(self, name, content):
        name = self.path(name)
        key = join(self.location, name)
        params = self._get_write_parameters(key, content)
        if not name.startswith("uploads/_versions/"):
            params["IfNoneMatch"] = "*"
        content.seek(0)
        self.client.put_object(Bucket=self.bucket_name, Key=key, Body=content, **params)
        self._reset()
        return name

    def delete(self, name):
        super().delete(self.path(name))
        self._reset()

    def makedirs(self, name):
        self.client.put_object(Bucket=self.bucket_name, Key=join(self.location, self.path(name)) + "/", Body=b"")

    def move(self, old_file_name, new_file_name, allow_overwrite=False):
        old, new = self.path(old_file_name), self.path(new_file_name)
        key = join(self.location, old)
        if self._object(old)["Key"] != key:
            raise PermissionError("The original is read-only")
        if not allow_overwrite and self.exists(new):
            raise FileExistsError(new)
        self.client.copy_object(Bucket=self.bucket_name, Key=join(self.location, new),
                                CopySource={"Bucket": self.bucket_name, "Key": key})
        self.delete(old)

    def rmtree(self, name):
        name = self.path(name)
        if name == "uploads":
            raise PermissionError("Cannot remove the upload root")
        prefix = join(self.location, name) + "/"
        for item in self.bucket.objects.filter(Prefix=prefix):
            item.delete()
        self._reset()

    def setpermission(self, name):
        pass  # Access is controlled by the bucket policy.
