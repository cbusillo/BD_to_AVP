import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import framework_dsyms

VENDOR = framework_dsyms.REPOSITORY_ROOT / "macos/Vendor"


class FrameworkDsymTests(unittest.TestCase):
    def test_every_player_framework_ships_matching_dsyms(self) -> None:
        xcframeworks = sorted(VENDOR.glob("*.xcframework"), key=lambda path: path.name)
        self.assertTrue(xcframeworks)
        for xcframework in xcframeworks:
            with self.subTest(xcframework.name):
                framework_dsyms.verify(xcframework)

    def test_dsym_from_another_slice_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / "Edge264MVC.xcframework"
            shutil.copytree(VENDOR / copy.name, copy, symlinks=True)
            device = copy / "xros-arm64/dSYMs/Edge264MVC.framework.dSYM"
            shutil.rmtree(device)
            shutil.copytree(copy / "xros-arm64_x86_64-simulator/dSYMs/Edge264MVC.framework.dSYM", device)

            with self.assertRaisesRegex(RuntimeError, "does not match"):
                framework_dsyms.verify(copy)

    def test_debug_information_names_no_build_machine_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            source = work / "example.c"
            source.write_text('#include <stdio.h>\nint example(void) { return puts("x"); }\n', encoding="utf-8")
            sdk = subprocess.run(
                ["/usr/bin/xcrun", "--show-sdk-path"], capture_output=True, text=True, check=True
            ).stdout.strip()
            obj = work / "example.o"
            flags = framework_dsyms.compile_flags(work)
            subprocess.run(
                ["/usr/bin/xcrun", "clang", "-c", "-isysroot", sdk, *flags, str(source), "-o", str(obj)],
                cwd=work,
                check=True,
                capture_output=True,
            )
            debug_information = obj.read_bytes()
        for build_path in (str(work), str(framework_dsyms.developer_directory())):
            with self.subTest(build_path=build_path):
                self.assertNotIn(build_path.encode(), debug_information)


if __name__ == "__main__":
    unittest.main()
