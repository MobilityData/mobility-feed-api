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
# The released gtfs-validator images build their jar without the git tag in context,
# so a 9.0.1 image's jar says 9.0.1-SNAPSHOT.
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
            return value.strip().removesuffix(SNAPSHOT_SUFFIX)
    raise ValueError(f"No Implementation-Version in {jar_path}")
