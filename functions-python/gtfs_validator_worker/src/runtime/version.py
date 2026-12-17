#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
import zipfile

MANIFEST = "META-INF/MANIFEST.MF"
SNAPSHOT_SUFFIX = "-SNAPSHOT"


def read_jar_version(jar_path: str) -> str:
    """The validator version, from the jar manifest's `Implementation-Version`.

    The same value the validator's `VersionResolver` reports, so report file names and
    database rows match the ones the web validator produced.
    """
    with zipfile.ZipFile(jar_path) as jar:
        manifest = jar.read(MANIFEST).decode("utf-8")
    for line in manifest.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Implementation-Version" and value.strip():
            version = value.strip()
            # Reports would be published under a version that was never released.
            if version.endswith(SNAPSHOT_SUFFIX):
                raise ValueError(f"{jar_path} is an unreleased build: {version}")
            return version
    raise ValueError(f"No Implementation-Version in {jar_path}")
