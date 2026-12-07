cmake_minimum_required(VERSION 3.16)
project(cns_rpi VERSION 1.0.10 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

add_compile_options(-Wall -Wextra)

find_package(nlohmann_json 3.2.0 REQUIRED)
find_program(PYTHON3_EXECUTABLE python3 REQUIRED)

enable_testing()

find_package(PkgConfig REQUIRED)
pkg_check_modules(MOSQUITTO REQUIRED IMPORTED_TARGET libmosquitto)

# cns_rpi_core：uart/、config/ 等和 main() 无关的业务代码单独成库，
# 这样 tests/ 下的单测能直接链接这些代码，不用把 main() 也一起拖进测试二进制。
add_library(cns_rpi_core
    src/logging/logger.cpp
    src/uart/serial_port.cpp
    src/uart/mavlink_link.cpp
    src/uart/mavlink_port_discovery.cpp
    src/config/app_config.cpp
    src/config/startup_summary.cpp
    src/state/state_store.cpp
    src/protocol/telemetry_decoder.cpp
    src/protocol/extension_decoder.cpp
    src/protocol/identity.cpp
    src/device/device_binding_store.cpp
    src/device_status/device_status.cpp
    src/device_status/health_tracker.cpp
    src/payload/json_serializer.cpp
    src/telemetry/publisher.cpp
    src/mqtt/topic.cpp
    src/registration/registration_payload.cpp
    src/registration/registration_state.cpp
    src/runtime_status/runtime_status.cpp
    src/runtime_status/device_session.cpp
    src/experiment/pi_link_inspection.cpp
    src/experiment/video_request.cpp
    src/experiment/video_experiment.cpp
    src/experiment/rtk_base_request.cpp
    src/experiment/rtk_base_experiment.cpp
    src/experiment/gnss_request.cpp
    src/experiment/gnss_experiment.cpp
    src/gnss/raw_frame.cpp
    src/imu/bmi088.cpp
    src/imu/stream.cpp
    src/rtk/base_station.cpp
    src/rtk/rtcm_encoder.cpp
    src/rtk/px4_session.cpp
    src/rtk/experiment_service.cpp
    src/video/video_manager.cpp
    src/experiment/link_lab.cpp
    src/experiment/uart_echo_request.cpp
    src/experiment/m1_request.cpp
    src/experiment/deferred_serial_request.cpp
    src/experiment/m1_protocol.cpp
    src/experiment/m1_transaction.cpp
    src/experiment/serial_affinity.cpp
    src/experiment/pi_baud_change.cpp
    src/experiment/startup_baud_recovery.cpp
  src/experiment/uart_echo_protocol.cpp
  src/experiment/uart_echo_transaction.cpp
    src/config_command/command_parser.cpp
    src/config_command/config_updater.cpp
    src/config_command/config_store.cpp
    src/config_command/command_processor.cpp
    src/command_feedback/result_feedback.cpp
    src/control_command/control_command.cpp
    src/control_command/control_transaction.cpp
    src/control_command/control_endpoint.cpp
    src/control_command/endpoint_revalidation.cpp
    src/control_test/control_test_cli.cpp
    src/cellular/cellular_snapshot.cpp
    src/cellular/cellular_status.cpp
    src/platform/systemd_watchdog.cpp
)
target_include_directories(cns_rpi_core PUBLIC src)
# src/mavlink 是从固件仓库 Third_Party/mavlink/ 原样同步的官方生成头文件（common/standard/minimal），
# 只读、不改；SYSTEM 让 -Wall -Wextra 不对这批第三方代码报警，只管我们自己写的代码。
target_include_directories(cns_rpi_core SYSTEM PUBLIC src/mavlink)
target_link_libraries(cns_rpi_core PUBLIC nlohmann_json::nlohmann_json)

# cns_rpi_mqtt 独立成库，不并入 cns_rpi_core：只有它需要链接真实的
# libmosquitto，这样 cns_rpi_core 的其他消费者（各 test_* target）
# 不会被迫在链接时也依赖 libmosquitto。
add_library(cns_rpi_mqtt src/mqtt/mqtt_client.cpp)
target_include_directories(cns_rpi_mqtt PUBLIC src)
target_link_libraries(cns_rpi_mqtt PUBLIC cns_rpi_core PkgConfig::MOSQUITTO)


add_library(cns_rpi_config_request src/config_command/config_request.cpp)
target_include_directories(cns_rpi_config_request PUBLIC src)
target_link_libraries(cns_rpi_config_request PUBLIC cns_rpi_core cns_rpi_mqtt)

add_executable(test_mqtt_client tests/test_mqtt_client.cpp)
target_link_libraries(test_mqtt_client PRIVATE cns_rpi_mqtt)
target_compile_definitions(test_mqtt_client PRIVATE SOURCE_DIR="${CMAKE_SOURCE_DIR}")
add_test(NAME mqtt_client COMMAND test_mqtt_client)

add_executable(cns_rpi src/main.cpp)
target_compile_definitions(cns_rpi PRIVATE CNS_RPI_VERSION="${PROJECT_VERSION}")
add_test(NAME release_cli COMMAND ${PYTHON3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_release_cli.py $<TARGET_FILE:cns_rpi>)
add_test(NAME release_deploy COMMAND ${PYTHON3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_release_deploy.py $<TARGET_FILE:cns_rpi>)
target_link_libraries(cns_rpi PRIVATE cns_rpi_core cns_rpi_mqtt)

add_executable(test_command_feedback tests/test_command_feedback.cpp)
target_link_libraries(test_command_feedback PRIVATE cns_rpi_core)
add_test(NAME command_feedback COMMAND test_command_feedback)

add_executable(command_feedback_fixture tests/command_feedback_fixture.cpp)
target_link_libraries(command_feedback_fixture PRIVATE cns_rpi_core)
add_test(NAME command_feedback_gateway COMMAND ${PYTHON3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_command_feedback_gateway.py
    $<TARGET_FILE:cns_rpi> $<TARGET_FILE:gnss_mavlink_fixture>
    $<TARGET_FILE:command_feedback_fixture>)

add_executable(test_bmi088_decoder tests/test_bmi088_decoder.cpp)
target_link_libraries(test_bmi088_decoder PRIVATE cns_rpi_core)
target_compile_definitions(test_bmi088_decoder PRIVATE SOURCE_DIR="${CMAKE_SOURCE_DIR}")
add_test(NAME bmi088_decoder COMMAND test_bmi088_decoder)
add_executable(test_imu_stream tests/test_imu_stream.cpp)
target_link_libraries(test_imu_stream PRIVATE cns_rpi_core)
target_compile_definitions(test_imu_stream PRIVATE SOURCE_DIR="${CMAKE_SOURCE_DIR}")
add_test(NAME imu_stream COMMAND test_imu_stream)
add_executable(imu_mavlink_fixture tests/imu_mavlink_fixture.cpp)
target_link_libraries(imu_mavlink_fixture PRIVATE cns_rpi_core)
target_compile_definitions(imu_mavlink_fixture PRIVATE SOURCE_DIR="${CMAKE_SOURCE_DIR}")
add_test(NAME imu_gateway COMMAND ${PYTHON3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_imu_gateway.py
    $<TARGET_FILE:cns_rpi> $<TARGET_FILE:imu_mavlink_fixture>)
add_test(NAME imu_contract COMMAND ${PYTHON3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_imu_contract.py)

foreach(gnss_test raw_frame request experiment)
  add_executable(test_gnss_${gnss_test} tests/test_gnss_${gnss_test}.cpp)
  target_link_libraries(test_gnss_${gnss_test} PRIVATE cns_rpi_core)
  add_test(NAME gnss_${gnss_test} COMMAND test_gnss_${gnss_test})
endforeach()

add_executable(gnss_mavlink_fixture tests/gnss_mavlink_fixture.cpp)
target_include_directories(gnss_mavlink_fixture SYSTEM PRIVATE src/mavlink)
add_test(NAME gnss_gateway COMMAND ${PYTHON3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_gnss_gateway.py
    $<TARGET_FILE:cns_rpi> $<TARGET_FILE:gnss_mavlink_fixture>)

foreach(rtk_test base_station rtcm_encoder px4_session base_request base_experiment experiment_service)
  add_executable(test_rtk_${rtk_test} tests/test_rtk_${rtk_test}.cpp)
  target_link_libraries(test_rtk_${rtk_test} PRIVATE cns_rpi_core)
  add_test(NAME rtk_${rtk_test} COMMAND test_rtk_${rtk_test})
endforeach()
target_compile_definitions(test_rtk_base_station PRIVATE SOURCE_DIR="${CMAKE_SOURCE_DIR}")
target_compile_definitions(test_rtk_experiment_service PRIVATE SOURCE_DIR="${CMAKE_SOURCE_DIR}")

add_executable(rtk_mavlink_fixture tests/rtk_mavlink_fixture.cpp)
target_include_directories(rtk_mavlink_fixture SYSTEM PRIVATE src/mavlink)
add_test(NAME rtk_base_gateway COMMAND ${PYTHON3_EXECUTABLE}
    ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_rtk_base_gateway.py
    $<TARGET_FILE:cns_rpi> $<TARGET_FILE:rtk_mavlink_fixture>)

add_executable(cns_control_test src/control_test/main.cpp)
target_link_libraries(cns_control_test PRIVATE cns_rpi_core)

add_executable(test_mavlink_link tests/test_mavlink_link.cpp)
target_link_libraries(test_mavlink_link PRIVATE cns_rpi_core)
add_test(NAME mavlink_link COMMAND test_mavlink_link)

add_executable(test_mavlink_port_discovery tests/test_mavlink_port_discovery.cpp)
target_link_libraries(test_mavlink_port_discovery PRIVATE cns_rpi_core)
add_test(NAME mavlink_port_discovery COMMAND test_mavlink_port_discovery)

add_executable(test_app_config tests/test_app_config.cpp)
target_link_libraries(test_app_config PRIVATE cns_rpi_core)
add_test(NAME app_config COMMAND test_app_config)

add_executable(test_startup_summary tests/test_startup_summary.cpp)
target_link_libraries(test_startup_summary PRIVATE cns_rpi_core)
add_test(NAME startup_summary COMMAND test_startup_summary)

add_executable(test_logger tests/test_logger.cpp)
target_link_libraries(test_logger PRIVATE cns_rpi_core)
add_test(NAME logger COMMAND test_logger)

add_executable(test_state_store tests/test_state_store.cpp)
target_link_libraries(test_state_store PRIVATE cns_rpi_core)
add_test(NAME state_store COMMAND test_state_store)

add_executable(test_telemetry_decoder tests/test_telemetry_decoder.cpp)
target_link_libraries(test_telemetry_decoder PRIVATE cns_rpi_core)
add_test(NAME telemetry_decoder COMMAND test_telemetry_decoder)

add_executable(test_extension_decoder tests/test_extension_decoder.cpp)
target_link_libraries(test_extension_decoder PRIVATE cns_rpi_core)
add_test(NAME extension_decoder COMMAND test_extension_decoder)

add_executable(test_identity tests/test_identity.cpp)
target_link_libraries(test_identity PRIVATE cns_rpi_core)
add_test(NAME identity COMMAND test_identity)

add_executable(test_device_binding_store tests/test_device_binding_store.cpp)
target_link_libraries(test_device_binding_store PRIVATE cns_rpi_core)
add_test(NAME device_binding_store COMMAND test_device_binding_store)

add_executable(test_json_serializer tests/test_json_serializer.cpp)
target_link_libraries(test_json_serializer PRIVATE cns_rpi_core)
add_test(NAME json_serializer COMMAND test_json_serializer)

add_executable(test_mqtt_topic tests/test_mqtt_topic.cpp)
target_link_libraries(test_mqtt_topic PRIVATE cns_rpi_core)
add_test(NAME mqtt_topic COMMAND test_mqtt_topic)

add_executable(test_telemetry_publisher tests/test_telemetry_publisher.cpp)
target_link_libraries(test_telemetry_publisher PRIVATE cns_rpi_core)
add_test(NAME telemetry_publisher COMMAND test_telemetry_publisher)

add_executable(test_registration_payload tests/test_registration_payload.cpp)
target_link_libraries(test_registration_payload PRIVATE cns_rpi_core)
add_test(NAME registration_payload COMMAND test_registration_payload)

add_executable(test_registration_state tests/test_registration_state.cpp)
target_link_libraries(test_registration_state PRIVATE cns_rpi_core)
add_test(NAME registration_state COMMAND test_registration_state)

add_executable(test_device_status tests/test_device_status.cpp)
target_link_libraries(test_device_status PRIVATE cns_rpi_core)
add_test(NAME device_status COMMAND test_device_status)

add_executable(test_device_health tests/test_device_health.cpp)
target_link_libraries(test_device_health PRIVATE cns_rpi_core)
add_test(NAME device_health COMMAND test_device_health)

add_executable(test_device_status_process tests/test_device_status_process.cpp)
target_link_libraries(test_device_status_process PRIVATE cns_rpi_mqtt)
target_compile_definitions(test_device_status_process PRIVATE
    SOURCE_DIR="${CMAKE_SOURCE_DIR}" CNS_RPI_EXECUTABLE="$<TARGET_FILE:cns_rpi>"
    EXPECTED_RPI_VERSION="${PROJECT_VERSION}")
add_dependencies(test_device_status_process cns_rpi)
add_test(NAME device_status_process COMMAND test_device_status_process)

add_executable(test_runtime_status tests/test_runtime_status.cpp)
target_link_libraries(test_runtime_status PRIVATE cns_rpi_core)
add_test(NAME runtime_status COMMAND test_runtime_status)

add_executable(test_pi_link_inspection tests/test_pi_link_inspection.cpp)
target_link_libraries(test_pi_link_inspection PRIVATE cns_rpi_core)
add_test(NAME pi_link_inspection COMMAND test_pi_link_inspection)

add_executable(test_video_request tests/test_video_request.cpp)
target_link_libraries(test_video_request PRIVATE cns_rpi_core)
add_test(NAME video_request COMMAND test_video_request)

add_executable(test_video_manager tests/test_video_manager.cpp)
target_link_libraries(test_video_manager PRIVATE cns_rpi_core)
add_test(NAME video_manager COMMAND test_video_manager)

add_executable(test_video_experiment tests/test_video_experiment.cpp)
target_link_libraries(test_video_experiment PRIVATE cns_rpi_core)
add_test(NAME video_experiment COMMAND test_video_experiment)

add_executable(test_link_lab tests/test_link_lab.cpp)
target_link_libraries(test_link_lab PRIVATE cns_rpi_core)
add_test(NAME link_lab COMMAND test_link_lab)

add_executable(test_uart_echo_request tests/test_uart_echo_request.cpp)
target_link_libraries(test_uart_echo_request PRIVATE cns_rpi_core)
add_test(NAME uart_echo_request COMMAND test_uart_echo_request)

add_executable(test_m1_request tests/test_m1_request.cpp)
target_link_libraries(test_m1_request PRIVATE cns_rpi_core)
add_test(NAME m1_request COMMAND test_m1_request)

add_executable(test_deferred_serial_request tests/test_deferred_serial_request.cpp)
target_link_libraries(test_deferred_serial_request PRIVATE cns_rpi_core)
add_test(NAME deferred_serial_request COMMAND test_deferred_serial_request)

add_executable(test_m1_protocol tests/test_m1_protocol.cpp)
target_link_libraries(test_m1_protocol PRIVATE cns_rpi_core)
add_test(NAME m1_protocol COMMAND test_m1_protocol)

add_executable(test_m1_transaction tests/test_m1_transaction.cpp)
target_link_libraries(test_m1_transaction PRIVATE cns_rpi_core)
add_test(NAME m1_transaction COMMAND test_m1_transaction)

add_executable(test_serial_affinity tests/test_serial_affinity.cpp)
target_link_libraries(test_serial_affinity PRIVATE cns_rpi_core)
add_test(NAME serial_affinity COMMAND test_serial_affinity)

add_executable(test_pi_baud_change tests/test_pi_baud_change.cpp)
target_link_libraries(test_pi_baud_change PRIVATE cns_rpi_core)
add_test(NAME pi_baud_change COMMAND test_pi_baud_change)

add_executable(test_startup_baud_recovery tests/test_startup_baud_recovery.cpp)
target_link_libraries(test_startup_baud_recovery PRIVATE cns_rpi_core)
add_test(NAME startup_baud_recovery COMMAND test_startup_baud_recovery)

add_executable(test_uart_echo_protocol tests/test_uart_echo_protocol.cpp)
target_link_libraries(test_uart_echo_protocol PRIVATE cns_rpi_core)
add_test(NAME uart_echo_protocol COMMAND test_uart_echo_protocol)

add_executable(test_uart_echo_transaction tests/test_uart_echo_transaction.cpp)
target_link_libraries(test_uart_echo_transaction PRIVATE cns_rpi_core)
add_test(NAME uart_echo_transaction COMMAND test_uart_echo_transaction)

add_executable(test_device_session tests/test_device_session.cpp)
target_link_libraries(test_device_session PRIVATE cns_rpi_core)
add_test(NAME device_session COMMAND test_device_session)

add_executable(test_command_parser tests/test_command_parser.cpp)
target_link_libraries(test_command_parser PRIVATE cns_rpi_core)
add_test(NAME command_parser COMMAND test_command_parser)

add_executable(test_control_command tests/test_control_command.cpp)
target_link_libraries(test_control_command PRIVATE cns_rpi_core)
add_test(NAME control_command COMMAND test_control_command)

add_executable(test_control_test_cli tests/test_control_test_cli.cpp)
target_link_libraries(test_control_test_cli PRIVATE cns_rpi_core)
add_test(NAME control_test_cli COMMAND test_control_test_cli)

add_executable(test_control_transaction tests/test_control_transaction.cpp)
target_link_libraries(test_control_transaction PRIVATE cns_rpi_core)
add_test(NAME control_transaction COMMAND test_control_transaction)

add_executable(test_control_endpoint tests/test_control_endpoint.cpp)
target_link_libraries(test_control_endpoint PRIVATE cns_rpi_core)
add_test(NAME control_endpoint COMMAND test_control_endpoint)

add_executable(test_endpoint_revalidation tests/test_endpoint_revalidation.cpp)
target_link_libraries(test_endpoint_revalidation PRIVATE cns_rpi_core)
add_test(NAME endpoint_revalidation COMMAND test_endpoint_revalidation)

add_executable(test_cellular_status tests/test_cellular_status.cpp)
target_link_libraries(test_cellular_status PRIVATE cns_rpi_core)
add_test(NAME cellular_status COMMAND test_cellular_status)

add_executable(test_cellular_snapshot tests/test_cellular_snapshot.cpp)
target_link_libraries(test_cellular_snapshot PRIVATE cns_rpi_core)
add_test(NAME cellular_snapshot COMMAND test_cellular_snapshot)

add_executable(test_systemd_watchdog tests/test_systemd_watchdog.cpp)
target_link_libraries(test_systemd_watchdog PRIVATE cns_rpi_core)
add_test(NAME systemd_watchdog COMMAND test_systemd_watchdog)

add_executable(test_config_updater tests/test_config_updater.cpp)
target_link_libraries(test_config_updater PRIVATE cns_rpi_core)
add_test(NAME config_updater COMMAND test_config_updater)

add_executable(test_config_store tests/test_config_store.cpp)
target_link_libraries(test_config_store PRIVATE cns_rpi_core)
add_executable(config_store_helper tests/config_store_helper.cpp)
target_compile_definitions(test_config_store PRIVATE
    CONFIG_STORE_HELPER_PATH="$<TARGET_FILE:config_store_helper>")
add_dependencies(test_config_store config_store_helper)
add_test(NAME config_store COMMAND test_config_store)

add_executable(test_command_processor tests/test_command_processor.cpp)
target_link_libraries(test_command_processor PRIVATE cns_rpi_core)
add_test(NAME command_processor COMMAND test_command_processor)

add_executable(test_config_request tests/test_config_request.cpp)
target_link_libraries(test_config_request PRIVATE cns_rpi_config_request)
add_test(NAME config_request COMMAND test_config_request)

add_executable(test_cns_rpi_service tests/test_cns_rpi_service.cpp)
target_compile_definitions(test_cns_rpi_service PRIVATE SOURCE_DIR="${CMAKE_SOURCE_DIR}")
add_test(NAME cns_rpi_service COMMAND test_cns_rpi_service)
add_executable(test_main_logging_contract tests/test_main_logging_contract.cpp)
target_compile_definitions(test_main_logging_contract PRIVATE SOURCE_DIR="${CMAKE_SOURCE_DIR}")
add_test(NAME main_logging_contract COMMAND test_main_logging_contract)
add_test(NAME apply_config_helper
    COMMAND ${PYTHON3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/test_apply_config_helper.py)
add_test(NAME migrate_telemetry_config
    COMMAND ${PYTHON3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/test_migrate_telemetry_config.py)
add_test(NAME migrate_deployed_config
    COMMAND ${PYTHON3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/tests/test_migrate_deployed_config.py)
add_test(NAME cellular_link_python
    COMMAND ${PYTHON3_EXECUTABLE} -m unittest -v tests.test_cellular_link)
set_tests_properties(cellular_link_python PROPERTIES WORKING_DIRECTORY ${CMAKE_SOURCE_DIR})
add_test(NAME cellular_dialup_python
    COMMAND ${PYTHON3_EXECUTABLE} -m unittest -v tests.test_cellular_dialup)
set_tests_properties(cellular_dialup_python PROPERTIES WORKING_DIRECTORY ${CMAKE_SOURCE_DIR})

foreach(maintenance_suite maintenance_install bootstrap_pi maintenance_client release_package ci_driver device_access factory_image lan_firstboot lanctl)
  add_test(NAME ${maintenance_suite}_python
    COMMAND ${PYTHON3_EXECUTABLE} -m unittest -v tests.test_${maintenance_suite})
  set_tests_properties(${maintenance_suite}_python PROPERTIES WORKING_DIRECTORY ${CMAKE_SOURCE_DIR})
endforeach()
