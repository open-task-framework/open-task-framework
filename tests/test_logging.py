# pylint: skip-file
# ruff: noqa
import logging
import os
import re
import shutil
import time
from datetime import datetime

import opentaskpy.otflogging


def test_log_redaction():
    redacted_string = opentaskpy.otflogging.REDACT_STRING

    # # Test a simple string
    log_message = "This is a test message"
    redacted_message = opentaskpy.otflogging.redact(log_message)
    assert redacted_message == "This is a test message"

    # Test a string with a sensitive key
    log_message = '{"password": "test1234", "username": "test"}'
    redacted_message = opentaskpy.otflogging.redact(log_message)
    assert (
        redacted_message
        == '{"password": "' + redacted_string + '", "username": "test"}'
    )

    log_message = '{"something": "-----BEGIN PRIVATE KEY-----\ntest1234\n-----END PRIVATE KEY-----"}'
    redacted_message = opentaskpy.otflogging.redact(log_message)
    assert redacted_message == '{"something": "' + redacted_string + '"}'

    log_message = '{"something": "-----BEGIN PRIVATE KEY-----\\ntest1234\\n-----END PRIVATE KEY-----"}'
    redacted_message = opentaskpy.otflogging.redact(log_message)
    assert redacted_message == '{"something": "' + redacted_string + '"}'

    # Without line breaks
    log_message = '{"something": "-----BEGIN PRIVATE KEY BLOCK-----test1234-----END PRIVATE KEY BLOCK-----"}'
    redacted_message = opentaskpy.otflogging.redact(log_message)
    assert redacted_message == '{"something": "' + redacted_string + '"}'


def test_define_log_file_name(env_vars, tmpdir, top_level_root_dir):
    # Pass in different task types and validate that the log file name is correct
    timestamp = datetime.now().strftime("%Y%m%d-") + r"\d{6}\.\d{3}"
    log_path = "logs"
    expected_result_regex = rf"{log_path}/no_task_id/{timestamp}_B_running.log"

    assert re.search(
        expected_result_regex, opentaskpy.otflogging._define_log_file_name(None, "B")
    )

    # Pass in a task ID and validate that the log file name is correct
    expected_result_regex = f"{log_path}/123/{timestamp}_B_running.log"
    assert re.search(
        expected_result_regex, opentaskpy.otflogging._define_log_file_name("123", "B")
    )

    # Manually override the log directory and validate that the path changes
    os.environ["OTF_LOG_DIRECTORY"] = str(tmpdir)
    expected_result_regex = rf"{tmpdir}/no_task_id/{timestamp}_B_running.log"
    assert re.search(
        expected_result_regex, opentaskpy.otflogging._define_log_file_name(None, "B")
    )

    # unset the environment variable
    del os.environ["OTF_LOG_DIRECTORY"]

    # Set a run prefix and check that log file names correlate
    os.environ["OTF_LOG_RUN_PREFIX"] = "test"
    expected_result = rf"{log_path}/no_task_id/test_B_running.log"
    assert opentaskpy.otflogging._define_log_file_name(None, "B") == expected_result

    # unset the environment variable if it's set
    if "OTF_LOG_RUN_PREFIX" in os.environ:
        del os.environ["OTF_LOG_RUN_PREFIX"]

    # Call the function to get the current name prefix, then call it again and validate the prefix is the same
    log_filename = opentaskpy.otflogging._define_log_file_name(None, "B")
    # Sleep 1 second to make sure the filename would have changed
    import time

    time.sleep(1)
    assert log_filename == opentaskpy.otflogging._define_log_file_name(None, "B")

    # Set an OTF_RUN_ID and validate that the directory name gets set to that
    os.environ["OTF_RUN_ID"] = "some-run-id"
    expected_result_regex = (
        rf"{log_path}/some-run-id/{timestamp}_B_some-task-id_running.log"
    )
    assert re.search(
        expected_result_regex,
        opentaskpy.otflogging._define_log_file_name("some-task-id", "B"),
    )

    # unset the environment variable if it's set
    if "OTF_RUN_ID" in os.environ:
        del os.environ["OTF_RUN_ID"]

    # Pass no task type, and expect None in it's place
    expected_result_regex = rf"{log_path}/no_task_id/{timestamp}_running.log"
    assert re.search(
        expected_result_regex, opentaskpy.otflogging._define_log_file_name(None, None)
    )


def test_init_logging(env_vars, top_level_root_dir):
    # Call init logging function and ensure that the returned logger includes a TaskFileHandler
    # pointing at the correct filename
    timestamp = datetime.now().strftime("%Y%m%d-") + r"\d{6}\.\d{3}"
    log_path = f"{top_level_root_dir}/logs"
    expected_result_regex = rf"{log_path}/some_task_id/{timestamp}_WRAPPER_running.log"
    logger = opentaskpy.otflogging.init_logging(
        "some.class.name1", task_id="some_task_id"
    )

    found_handler = False
    for log_handler in logger.handlers:
        if log_handler.__class__.__name__ == "TaskFileHandler":
            assert re.search(expected_result_regex, log_handler.baseFilename)
            found_handler = True
            break

    assert found_handler

    # Create a logger with a valid task type
    logger = opentaskpy.otflogging.init_logging(
        "some.class.name2", task_id="some_task_id", task_type="B"
    )
    expected_result_regex = rf"{log_path}/some_task_id/{timestamp}_B_running.log"
    # Find a handler of type TaskFileHandler in the logger
    found_handler = False
    for log_handler in logger.handlers:
        if log_handler.__class__.__name__ == "TaskFileHandler":
            assert re.search(expected_result_regex, log_handler.baseFilename)
            found_handler = True
            break

    assert found_handler

    # Disable logging via env variable and ensure there's no handler defined
    os.environ["OTF_NO_LOG"] = "1"
    logger = opentaskpy.otflogging.init_logging(
        "some.class.name3", task_id="some_task_id", task_type="B"
    )
    assert len(logger.handlers) == 0


def test_init_logging_logs_init_event_when_enabled(env_vars, tmpdir, caplog):
    os.environ["OTF_LOG_DIRECTORY"] = str(tmpdir)
    os.environ["OTF_LOG_LEVEL"] = "DEBUG"
    os.environ["OTF_LOG_INIT_EVENTS"] = "1"

    with caplog.at_level(logging.DEBUG):
        logger = opentaskpy.otflogging.init_logging(
            "some.class.init_events", task_id="some_task_id", task_type="B"
        )

    assert any(
        record.getMessage() == "Logging initialised" for record in caplog.records
    )

    opentaskpy.otflogging.close_log_file(logger, True)


def test_init_logging_env_log_level_sets_root_debug(env_vars):
    root_logger = logging.getLogger()
    original_level = root_logger.level
    original_handlers = list(root_logger.handlers)

    os.environ["OTF_LOG_LEVEL"] = "DEBUG"
    os.environ["OTF_NO_LOG"] = "1"

    opentaskpy.otflogging.init_logging(
        "some.class.root_logger", task_id="some_task_id", override_root_logger=True
    )

    assert logging.getLogger().getEffectiveLevel() == logging.DEBUG

    root_logger.setLevel(original_level)
    root_logger.handlers = original_handlers


def test_get_latest_log_file(env_vars):
    # Setup some dummy log files
    log_path = "test/testLogs"
    os.environ["OTF_LOG_DIRECTORY"] = log_path
    # Set debug logging
    opentaskpy.otflogging.logger.setLevel(logging.DEBUG)

    last_created_file = None

    # Empty the log directory
    shutil.rmtree(log_path, ignore_errors=True)

    # loop 1 to 10
    for _ in range(1, 11):
        log_file_name = opentaskpy.otflogging._define_log_file_name(None, "B")
        # Ensure the directory exists, if not, create it
        if not os.path.exists(os.path.dirname(log_file_name)):
            os.makedirs(os.path.dirname(log_file_name))

        # Create the file
        with open(log_file_name, "w") as f:
            f.write("test")
        # Sleep 1 second to make sure the filename would have changed
        time.sleep(0.01)
        # Clear the prefix which will have been set in the environment
        del os.environ["OTF_LOG_RUN_PREFIX"]
        last_created_file = log_file_name

    # Run the function to see what it thinks the latest file is,
    # this should return none, because they are all in the _running state to being with
    assert opentaskpy.otflogging.get_latest_log_file(None, "B") is None

    # Rename the last created file to remove the _running suffix
    os.rename(last_created_file, last_created_file.replace("_running", ""))
    last_created_file = last_created_file.replace("_running", "")

    # Check the rename worked
    assert os.path.exists(last_created_file)

    # Run the function again and validate that it still returns nothing
    assert opentaskpy.otflogging.get_latest_log_file(None, "B") is None

    # Rename this file to _failed
    failed_file = last_created_file.replace("_B", "_B_failed")
    os.rename(last_created_file, failed_file)
    # Check the rename worked
    assert os.path.exists(failed_file)

    # Run the function again and validate that it returns this file
    print("Testing finding a failed log to resume from")
    print(f"Expect to find {failed_file}")
    assert opentaskpy.otflogging.get_latest_log_file(None, "B") == failed_file

    # Create a new file that has succeeded, make sure it still returns None, as the latest
    # state is success
    log_file_name = opentaskpy.otflogging._define_log_file_name(None, "B")
    # Write to the file
    with open(log_file_name, "w") as f:
        f.write("test")
    # Rename the file to remove the _running suffix
    os.rename(log_file_name, log_file_name.replace("_running", ""))

    # Run the function again and validate that it returns nothing, as last state is success
    assert opentaskpy.otflogging.get_latest_log_file(None, "B") is None


def test_get_latest_log_file_stale_running(env_vars):
    """Test that _running logs are handled correctly based on OTF_STALE_RUNNING_LOG_SECONDS.

    Scenarios covered:
    1. _running only, no env var                                                 → None
    2. _running only, env var set, file is fresh                                 → None
    3. _running only, env var set, file is stale                                 → _running returned
    4. _failed (later timestamp) + stale _running (earlier), env var set         → _failed wins
    5. _failed (earlier timestamp) + _running (later), NO env var                → _failed wins  (running ignored by regex)
    6. _failed (earlier timestamp) + stale _running (later), env var set         → _running wins (latest by filename)
    """
    log_path = "test/testLogs"
    os.environ["OTF_LOG_DIRECTORY"] = log_path
    opentaskpy.otflogging.logger.setLevel(logging.DEBUG)

    def reset_prefix():
        if "OTF_LOG_RUN_PREFIX" in os.environ:
            del os.environ["OTF_LOG_RUN_PREFIX"]

    def make_running_log():
        reset_prefix()
        log_file_name = opentaskpy.otflogging._define_log_file_name(None, "B")
        os.makedirs(os.path.dirname(log_file_name), exist_ok=True)
        with open(log_file_name, "w") as f:
            f.write("test")
        return log_file_name

    def make_failed_log():
        reset_prefix()
        log_file_name = opentaskpy.otflogging._define_log_file_name(None, "B")
        failed_name = log_file_name.replace("_running", "_failed")
        os.makedirs(os.path.dirname(log_file_name), exist_ok=True)
        with open(log_file_name, "w") as f:
            f.write("test")
        os.rename(log_file_name, failed_name)
        return failed_name

    def backdate(path, seconds_ago):
        t = time.time() - seconds_ago
        os.utime(path, (t, t))

    # -------------------------------------------------------------------------
    # Case 1: _running log only, no env var → None
    # -------------------------------------------------------------------------
    shutil.rmtree(log_path, ignore_errors=True)
    running_log = make_running_log()
    assert "OTF_STALE_RUNNING_LOG_SECONDS" not in os.environ
    assert opentaskpy.otflogging.get_latest_log_file(None, "B") is None

    # -------------------------------------------------------------------------
    # Case 2: _running log only, env var set, file is FRESH → None
    # -------------------------------------------------------------------------
    os.environ["OTF_STALE_RUNNING_LOG_SECONDS"] = "300"
    assert opentaskpy.otflogging.get_latest_log_file(None, "B") is None

    # -------------------------------------------------------------------------
    # Case 3: _running log only, env var set, file mtime backdated → _running returned
    # -------------------------------------------------------------------------
    backdate(running_log, 600)
    result = opentaskpy.otflogging.get_latest_log_file(None, "B")
    assert result == running_log

    # -------------------------------------------------------------------------
    # Case 4: stale _running (earlier filename timestamp) + _failed (later) + env var
    #         → _failed wins because it sorts last by filename timestamp
    # -------------------------------------------------------------------------
    time.sleep(0.02)
    failed_log = make_failed_log()
    backdate(running_log, 1200)
    result = opentaskpy.otflogging.get_latest_log_file(None, "B")
    assert result == failed_log

    # -------------------------------------------------------------------------
    # Case 5: _failed (earlier filename timestamp) + _running (later), NO env var
    #         → _failed wins because _running is excluded by the regex pattern
    # -------------------------------------------------------------------------
    shutil.rmtree(log_path, ignore_errors=True)
    del os.environ["OTF_STALE_RUNNING_LOG_SECONDS"]
    time.sleep(0.02)
    failed_log = make_failed_log()  # earlier timestamp
    time.sleep(0.02)
    running_log = make_running_log()  # later timestamp
    result = opentaskpy.otflogging.get_latest_log_file(None, "B")
    assert result == failed_log

    # -------------------------------------------------------------------------
    # Case 6: _failed (earlier filename timestamp) + stale _running (later), env var set
    #         → _running wins because it sorts last by filename timestamp AND is stale
    # -------------------------------------------------------------------------
    os.environ["OTF_STALE_RUNNING_LOG_SECONDS"] = "300"
    backdate(running_log, 600)
    result = opentaskpy.otflogging.get_latest_log_file(None, "B")
    assert result == running_log

    # Cleanup env
    del os.environ["OTF_STALE_RUNNING_LOG_SECONDS"]


def test_close_log_file(env_vars, tmpdir):
    os.environ["OTF_LOG_DIRECTORY"] = f"{tmpdir}/test/testLogs"

    # Create a logger and log something to it
    logger = opentaskpy.otflogging.init_logging(
        "some.class.name4", task_id="some_task_id", task_type="B"
    )
    logger.info("test")

    # Find a handler of type TaskFileHandler in the logger
    found_handler = None
    for log_handler in logger.handlers:
        logging.info(log_handler)
        if log_handler.__class__.__name__ == "TaskFileHandler":
            found_handler = log_handler
            break

    assert found_handler is not None

    # Now the file should exist, we will close it with a success state and then check it's been renamed
    opentaskpy.otflogging.close_log_file(logger, True)

    # Check the file has been renamed
    assert os.path.exists(found_handler.baseFilename.replace("_running", ""))

    # Now create a new logger and log something to it
    logger = opentaskpy.otflogging.init_logging(
        "some.class.name5", task_id="some_task_id", task_type="B"
    )
    logger.info("test")

    # Do the same, but make it fail
    opentaskpy.otflogging.close_log_file(logger, False)
    # Check the file has been renamed
    assert os.path.exists(
        logger.handlers[0].baseFilename.replace("_running", "_failed")
    )
