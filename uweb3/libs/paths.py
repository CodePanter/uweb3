"""Filesystem roots for request-facing, read-only resources."""

import ntpath
import os
import stat


class PathOutsideBase(ValueError):
    """The supplied path is not a permitted resource path."""


class BasePath:
    """A canonical, configured filesystem root.

    Resource paths are already decoded by the caller. Never URL-decode here.
    Internal symlinks are supported by resolving their canonical target;
    symlinks to external resources are denied. Keep root parents and directory
    topology under administrator control.
    """

    def __init__(self, path):
        self.root = os.path.realpath(os.fspath(path))

    @classmethod
    def from_config(cls, application_path, configured_path):
        """Resolve a trusted configuration path relative to the application root."""
        return cls(
            os.path.join(os.fspath(application_path), os.fspath(configured_path))
        )

    def resolve(self, resource, *, url_path=False):
        """Return a canonical descendant path, without opening it."""
        try:
            resource = os.fspath(resource)
        except TypeError as error:
            raise PathOutsideBase("Resource path must be text") from error
        if not isinstance(resource, str):
            raise PathOutsideBase("Resource path must be text")
        if url_path and resource.startswith("/") and not resource.startswith("//"):
            resource = resource[1:]
        if (
            not resource
            or os.path.isabs(resource)
            or ntpath.splitdrive(resource)[0]
            or "\\" in resource
            or any(ord(char) < 32 or ord(char) == 127 for char in resource)
            or ".." in resource.split("/")
        ):
            raise PathOutsideBase("Invalid relative resource path")
        candidate = os.path.realpath(os.path.join(self.root, resource))
        try:
            contained = os.path.commonpath((self.root, candidate)) == self.root
        except ValueError:
            contained = False
        if not contained or candidate == self.root:
            raise PathOutsideBase("Resource is outside its configured directory")
        return candidate

    def open(self, resource, mode="rb", *, encoding=None, url_path=False):
        """Open a regular file beneath this root, following no links at open time.

        Requires POSIX directory-descriptor and no-follow support. Resolving
        permitted internal links first and opening canonical components by dirfd
        avoids dereferencing a substituted symlink after the containment check.
        This is not a sandbox against privileged filesystem modifications,
        arbitrary mount changes, hardlinks, or moving trusted directory trees.
        """
        if mode not in ("r", "rb"):
            raise ValueError("BasePath is read-only")
        candidate = self.resolve(resource, url_path=url_path)
        if (
            os.open not in os.supports_dir_fd
            or not hasattr(os, "O_NOFOLLOW")
            or not hasattr(os, "O_DIRECTORY")
        ):
            raise NotImplementedError(
                "Safe resource opening requires POSIX dirfd support"
            )
        parts = os.path.relpath(candidate, self.root).split(os.sep)
        dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        # Open canonical root from a trusted configuration. Parent directories
        # must not be writable by untrusted parties.
        parent = os.open(self.root, dir_flags)
        fd = None
        try:
            for component in parts[:-1]:
                child = os.open(component, dir_flags, dir_fd=parent)
                os.close(parent)
                parent = child
            # Check before open, then recheck the descriptor. O_NONBLOCK prevents
            # a swapped FIFO from indefinitely blocking the request.
            info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise PathOutsideBase("Resource is not a regular file")
            fd = os.open(
                parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
            )
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise PathOutsideBase("Resource is not a regular file")
            stream = os.fdopen(fd, mode, encoding=encoding)
            fd = None  # stream owns the descriptor
            return stream
        finally:
            if fd is not None:
                os.close(fd)
            os.close(parent)
