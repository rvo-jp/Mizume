"""Package the already issued and linked extension through the standard wheel backend."""
from pathlib import Path
from shutil import copyfile

from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext


class PackExtension(build_ext):
    def build_extension(self, extension):
        destination = Path(self.get_ext_fullpath(extension.name))
        destination.parent.mkdir(parents=True, exist_ok=True)
        copyfile("native/_mizume_arrow_cents.abi3.so", destination)


setup(
    cmdclass={"build_ext": PackExtension},
    ext_modules=[Extension("mizume_arrow_cents._mizume_arrow_cents", [], py_limited_api=True)],
)
