from shared.helpers.task_execution.task_names import TASK_NAME_INFO, TaskName


def test_every_task_name_has_info():
    assert set(TASK_NAME_INFO) == set(TaskName)


def test_task_name_formats_as_its_value():
    # The tracker builds Cloud Task names with f-strings, so a member must format as
    # its stored value.
    assert f"{TaskName.GTFS_VALIDATION}" == "gtfs_validation"
    assert TaskName("gtfs_validation") is TaskName.GTFS_VALIDATION
