import unittest

from gbfs_validation_report import (
    NoticeGroup,
    all_files_have_system_errors,
    distinct_files,
    loaded_file_names,
    normalize_instance_path,
    notice_groups,
    remove_path_from_message,
    result_files,
    total_errors_count,
    validator_version,
)


def type_error(path: str, field: str = "is_installed") -> dict:
    return {
        "keyword": "type",
        "instancePath": path,
        "schemaPath": f"#/properties/data/properties/stations/items/properties/{field}",
        "message": f"{path}: expected type: Boolean, found: Integer",
    }


def enum_error(path: str, value: str) -> dict:
    return {
        "keyword": "enum",
        "instancePath": path,
        "schemaPath": "#/properties/data/properties/vehicle_types/items/properties/form_factor/enum",
        "message": f"{path}: {value} is not a valid enum value",
    }


def gbfs_file(name, language=None, errors=None, system_errors=None, url=None):
    return {
        "name": name,
        "url": url or f"https://example.com/{language or 'x'}/{name}.json",
        "version": "2.3",
        "language": language,
        "errors": errors or [],
        "systemErrors": system_errors or [],
    }


class TestGbfsValidationReport(unittest.TestCase):
    def test_reads_summary(self):
        result = {
            "summary": {"validatorVersion": "3.1.0", "files": [gbfs_file("gbfs")]}
        }
        self.assertEqual(validator_version(result), "3.1.0")
        self.assertEqual(len(result_files(result)), 1)
        self.assertEqual(result_files({}), [])
        self.assertIsNone(validator_version({}))

    def test_reads_unexpected_shapes_as_empty(self):
        for result in ([], None, "x", {"summary": []}, {"summary": {"files": {}}}):
            self.assertEqual(result_files(result), [])
            self.assertIsNone(validator_version(result))
        self.assertEqual(
            result_files({"summary": {"files": [None, gbfs_file("gbfs")]}}),
            [gbfs_file("gbfs")],
        )

    def test_validator_version_fits_column(self):
        result = {"summary": {"validatorVersion": "2.0.68-SNAPSHOT"}}
        self.assertEqual(validator_version(result), "2.0.68-SNA")

    def test_normalize_instance_path(self):
        self.assertEqual(
            normalize_instance_path("#/data/stations/8/rental_uris/2"),
            "#/data/stations/*/rental_uris/*",
        )
        self.assertEqual(
            normalize_instance_path("#/data/stations/12"), "#/data/stations/*"
        )
        self.assertEqual(normalize_instance_path("#/data/v2x"), "#/data/v2x")

    def test_remove_path_from_message(self):
        path = "#/data/stations/0/is_installed"
        self.assertEqual(
            remove_path_from_message(f"{path}: expected type: Boolean", path),
            "expected type: Boolean",
        )
        self.assertEqual(remove_path_from_message("no path here", ""), "no path here")

    def test_distinct_files_drops_exact_repeats(self):
        files = [gbfs_file("gbfs", url="u"), gbfs_file("gbfs", url="u")]
        self.assertEqual(len(distinct_files(files)), 1)

    def test_total_counts_each_error_once_across_languages(self):
        errors = [type_error("#/data/stations/0/is_installed")]
        files = [
            gbfs_file("station_status", "en", errors),
            gbfs_file("station_status", "fr", errors),
            gbfs_file("system_information", "en", [type_error("#/data/x")]),
        ]
        self.assertEqual(total_errors_count(files), 2)

    def test_total_ignores_system_errors(self):
        files = [
            gbfs_file(
                "station_status",
                system_errors=[{"error": "HTTP_ERROR_404", "message": "Not found"}],
            )
        ]
        self.assertEqual(total_errors_count(files), 0)

    def test_all_files_have_system_errors(self):
        failed = {"error": "CONNECTION_ERROR", "message": "timeout"}
        self.assertTrue(
            all_files_have_system_errors([gbfs_file("gbfs", system_errors=[failed])])
        )
        self.assertFalse(
            all_files_have_system_errors(
                [
                    gbfs_file("gbfs", system_errors=[failed]),
                    gbfs_file("system_information"),
                ]
            )
        )
        self.assertFalse(all_files_have_system_errors([]))

    def test_loaded_file_names_skip_files_that_failed_to_load(self):
        files = [
            gbfs_file("gbfs"),
            gbfs_file("vehicle_status", "en"),
            gbfs_file("vehicle_status", "fr"),
            gbfs_file(
                "geofencing_zones",
                system_errors=[{"error": "HTTP_ERROR_404", "message": "Not found"}],
            ),
        ]
        self.assertEqual(loaded_file_names(files), ["gbfs", "vehicle_status"])

    def test_notice_groups_group_by_normalized_path_and_message(self):
        files = [
            gbfs_file(
                "station_status",
                "en",
                [
                    type_error("#/data/stations/0/is_installed"),
                    type_error("#/data/stations/1/is_installed"),
                    type_error("#/data/stations/0/is_renting", "is_renting"),
                ],
            ),
            # Same errors in the French copy are not counted again.
            gbfs_file(
                "station_status", "fr", [type_error("#/data/stations/0/is_installed")]
            ),
        ]
        groups = notice_groups(files)
        self.assertEqual(
            groups,
            [
                NoticeGroup(
                    gbfs_file="station_status",
                    keyword="type",
                    message="expected type: Boolean, found: Integer",
                    schema_path="#/properties/data/properties/stations/items/properties/is_installed",
                    count=2,
                ),
                NoticeGroup(
                    gbfs_file="station_status",
                    keyword="type",
                    message="expected type: Boolean, found: Integer",
                    schema_path="#/properties/data/properties/stations/items/properties/is_renting",
                    count=1,
                ),
            ],
        )
        self.assertEqual(sum(g.count for g in groups), total_errors_count(files))

    def test_notice_groups_merge_enum_errors_with_different_values(self):
        files = [
            gbfs_file(
                "vehicle_types",
                errors=[
                    enum_error("#/data/vehicle_types/0/form_factor", "kick_scooter"),
                    enum_error("#/data/vehicle_types/1/form_factor", "bike"),
                ],
            )
        ]
        (group,) = notice_groups(files)
        self.assertEqual(group.message, "is not a valid enum value")
        self.assertEqual(group.count, 2)

    def test_notice_groups_keep_enum_message_with_one_value(self):
        files = [
            gbfs_file(
                "vehicle_types",
                errors=[
                    enum_error("#/data/vehicle_types/0/form_factor", "bike"),
                    enum_error("#/data/vehicle_types/1/form_factor", "bike"),
                ],
            )
        ]
        (group,) = notice_groups(files)
        self.assertEqual(group.message, "bike is not a valid enum value")
        self.assertEqual(group.count, 2)

    def test_notice_groups_truncate_to_column_width(self):
        error = type_error("#/data/x")
        error["schemaPath"] = "#/" + "p" * 300
        (group,) = notice_groups([gbfs_file("system_information", errors=[error])])
        self.assertEqual(len(group.schema_path), 255)


if __name__ == "__main__":
    unittest.main()
