import os
import glob
import json
import re
import shutil
import subprocess
import hashlib
import tempfile
import logging

logger = logging.getLogger(__name__)


def find_aapt_executable():
    """Locate aapt / aapt2 binary in Android SDK or system PATH."""
    # 1. Check system PATH
    which_aapt = shutil.which("aapt")
    if which_aapt:
        return which_aapt

    # 2. Check LOCALAPPDATA Android SDK
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        pattern = os.path.join(local_app_data, "Android", "Sdk", "build-tools", "*", "aapt.exe")
        matches = sorted(glob.glob(pattern), reverse=True)
        if matches:
            return matches[0]

    # 3. Check ANDROID_HOME / ANDROID_SDK_ROOT
    for env_var in ["ANDROID_HOME", "ANDROID_SDK_ROOT"]:
        val = os.environ.get(env_var)
        if val:
            pattern = os.path.join(val, "build-tools", "*", "aapt.exe")
            matches = sorted(glob.glob(pattern), reverse=True)
            if matches:
                return matches[0]

    return None


def calculate_sha256(file_obj_or_path):
    """Compute SHA-256 hash of a file path or file-like object."""
    hasher = hashlib.sha256()
    if isinstance(file_obj_or_path, str):
        with open(file_obj_or_path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                hasher.update(chunk)
    else:
        file_obj_or_path.seek(0)
        for chunk in file_obj_or_path.chunks():
            hasher.update(chunk)
        file_obj_or_path.seek(0)
    return hasher.hexdigest()


def inspect_metadata_json(content_or_file):
    """Parse output-metadata.json from Android Gradle build."""
    try:
        if hasattr(content_or_file, "read"):
            data = json.load(content_or_file)
        elif isinstance(content_or_file, (str, bytes)):
            data = json.loads(content_or_file)
        elif isinstance(content_or_file, dict):
            data = content_or_file
        else:
            return None

        package_name = data.get("applicationId", "")
        elements = data.get("elements", [])
        if elements:
            el = elements[0]
            version_code = el.get("versionCode")
            version_name = el.get("versionName")
            output_file = el.get("outputFile", "app-release.apk")
            return {
                "package_name": package_name,
                "version_code": int(version_code) if version_code is not None else None,
                "version_name": str(version_name) if version_name is not None else "",
                "output_file": output_file,
            }
    except Exception as e:
        logger.warning(f"Failed to inspect metadata JSON: {e}")
    return None


def inspect_apk(apk_file_or_path):
    """
    Extract package name, version name, version code, and SHA-256 hash
    from an APK file using aapt or manifest parsing.
    """
    result = {
        "package_name": "",
        "version_code": None,
        "version_name": "",
        "sha256": "",
        "file_size": 0,
    }

    temp_path = None
    try:
        if isinstance(apk_file_or_path, str):
            apk_path = apk_file_or_path
            result["file_size"] = os.path.getsize(apk_path)
            result["sha256"] = calculate_sha256(apk_path)
        else:
            result["file_size"] = getattr(apk_file_or_path, "size", 0)
            result["sha256"] = calculate_sha256(apk_file_or_path)

            # Write temporary file for aapt inspection
            suffix = ".apk"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                temp_path = tmp.name
                apk_file_or_path.seek(0)
                for chunk in apk_file_or_path.chunks():
                    tmp.write(chunk)
            apk_path = temp_path

        aapt = find_aapt_executable()
        if aapt and os.path.exists(apk_path):
            out = subprocess.check_output(
                [aapt, "dump", "badging", apk_path],
                text=True,
                errors="ignore",
                timeout=15,
            )
            first_line = out.splitlines()[0] if out else ""
            matches = dict(re.findall(r"(\w+)=\'([^\']+)\'", first_line))

            if "name" in matches:
                result["package_name"] = matches["name"]
            if "versionCode" in matches:
                try:
                    result["version_code"] = int(matches["versionCode"])
                except ValueError:
                    pass
            if "versionName" in matches:
                result["version_name"] = matches["versionName"]

    except Exception as e:
        logger.error(f"Error inspecting APK: {e}")
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass

    return result
