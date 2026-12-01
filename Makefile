SHELL := /bin/bash

# Local overrides (real IPs, devices, ports). See .env.example.
-include .env

VENV_DIR := .venv-whispeer
PYTHON := $(VENV_DIR)/bin/python
PIP := $(PYTHON) -m pip

SEED_DIR := .homeassistant-seed/base
RUNTIME_DIR := .homeassistant
DEV_CONFIG_DIR := $(RUNTIME_DIR)/dev
TEST_CONFIG_DIR := $(RUNTIME_DIR)/test

HA_IMAGE ?= ghcr.io/home-assistant/home-assistant:stable
DEV_CONTAINER ?= hass-dev
TEST_CONTAINER ?= hass-test
DEV_PORT ?= 8125
TEST_PORT ?= 8126
CUSTOM_COMPONENTS_CONTAINER_DIR ?= /workdir/custom_components
TZ ?= America/Monterrey
LANG ?= en_US.UTF-8

WHISPEER_TEST_MODE ?= 1
WHISPEER_USERNAME ?= john
WHISPEER_PASSWORD ?= doe
WHISPEER_BASE_URL ?= http://localhost:$(TEST_PORT)
WHISPEER_WS_URL ?= ws://localhost:$(TEST_PORT)/api/websocket
WHISPEER_CONTAINER_NAME ?= $(TEST_CONTAINER)
WHISPEER_BROWSER ?= chromium
WHISPEER_HEADED ?= 1
WHISPEER_SLOWMO_MS ?= 0
WHISPEER_HUMAN_SLOWMO_MS ?= 700
WHISPEER_TIMEOUT_MS ?= 4000
WHISPEER_STEP_DELAY_MS ?= 2000
WHISPEER_E2E_START_AT ?=
WHISPEER_E2E_STOP_AFTER ?=
WHISPEER_PRESERVE_STATE ?= 0
PYTEST_ARGS ?=
EFFECTIVE_WHISPEER_HEADED := $(if $(filter --headless,$(MAKECMDGOALS)),0,$(WHISPEER_HEADED))
EFFECTIVE_WHISPEER_HEADED := $(if $(filter --human,$(MAKECMDGOALS)),1,$(EFFECTIVE_WHISPEER_HEADED))
EFFECTIVE_WHISPEER_SLOWMO_MS := $(if $(filter --human,$(MAKECMDGOALS)),$(WHISPEER_HUMAN_SLOWMO_MS),$(WHISPEER_SLOWMO_MS))

BROADLINK_RM4_MINI_IP ?= 192.168.1.7
BROADLINK_RM4_PRO_IP ?= 192.168.1.8

# MQTT: local brokers for dev/test. The dev broker can bridge Zigbee2MQTT IR
# emitters from an upstream broker (MQTT_UPSTREAM_HOST, empty = no bridge).
MQTT_IMAGE ?= eclipse-mosquitto:2
MQTT_DEV_CONTAINER ?= mqtt-dev
MQTT_TEST_CONTAINER ?= mqtt-test
MQTT_DEV_PORT ?= 3125
MQTT_TEST_PORT ?= 3126
MQTT_DEV_DIR := $(RUNTIME_DIR)/mqtt-dev
MQTT_TEST_DIR := $(RUNTIME_DIR)/mqtt-test
MQTT_UPSTREAM_HOST ?=
MQTT_UPSTREAM_PORT ?= 1883
Z2M_BASE_TOPIC ?= zigbee2mqtt
Z2M_IR_DEVICES ?=
DEV_NETWORK ?= whispeer-dev
TEST_NETWORK ?= whispeer-test
# Cached (anonymized) IR emitters replayed by the simulator in test, and in dev
# when there is no upstream. Refresh with `make capture-mqtt`.
MQTT_CACHE_FILE ?= .homeassistant-seed/mqtt/ir_emitters.json
MQTT_SIM_DEV_CONTAINER ?= mqtt-sim-dev
MQTT_SIM_TEST_CONTAINER ?= mqtt-sim-test

# Args: container, network, broker host
define start_mqtt_simulator
	@if [ -n "$$(docker ps -aq -f name=^/$(1)$$)" ]; then docker rm -f $(1) >/dev/null; fi
	@if [ -f "$(MQTT_CACHE_FILE)" ]; then \
		docker run -d --name $(1) --network $(2) --restart=no \
		  -v "$(CURDIR)/scripts/mqtt_ir_simulator.py:/whispeer/mqtt_ir_simulator.py:ro" \
		  -v "$(CURDIR)/$(MQTT_CACHE_FILE):/whispeer/ir_emitters.json:ro" \
		  --entrypoint python3 $(HA_IMAGE) -u /whispeer/mqtt_ir_simulator.py \
		  --host $(3) --cache /whispeer/ir_emitters.json >/dev/null && echo "Started $(1) from $(MQTT_CACHE_FILE)"; \
	fi
endef

.DEFAULT_GOAL := help


BACKEND_PYTEST_TARGETS := custom_components/whispeer/tests
BACKEND_MARK_EXPR := not integration and not e2e and not rf_fast
FRONTEND_PYTEST_TARGETS := tests/test_websocket_integration.py tests/test_whispeer_rspec.py
FRONTEND_MARK_EXPR := integration or e2e or rf_fast


.PHONY: help install setup setup-dev setup-test setup_broadlink configure-dev-runtime dev r l test test_backend test_frontend test_frontend_dev test_frontend_run --headless --human \
	hass-dev hass-test wait-dev wait-test stop-dev stop-test refresh-seed \
	mqtt-dev mqtt-test stop-mqtt-dev stop-mqtt-test mqtt-sim-dev capture-mqtt \
	clean-test-state

--headless:
	@:

--human:
	@:

help:
	@printf "Available targets:\n"
	@printf "  make setup              Prepare seeded dev/test Home Assistant runtimes\n"
	@printf "  make dev                Recreate and start the development Home Assistant\n"
	@printf "  make r                  Restart hass-dev if it exists, otherwise create it\n"
	@printf "  make l                  Follow logs from hass-dev\n"
	@printf "  make test               Run the full backend + websocket + one-tab Playwright flow\n"
	@printf "  make test_backend       Run the backend-only pytest flow\n"
	@printf "  make test_frontend      Run websocket integration + one-tab RSpec-style E2E against hass-test\n"
	@printf "                         Pass -- --human to run headed with slower motion for manual following\n"
	@printf "  make test_frontend_dev  Run websocket integration + one-tab RSpec-style E2E against hass-dev\n"
	@printf "  make setup_broadlink    Override Broadlink IPs in the dev runtime\n"
	@printf "  make mqtt-dev           (Re)start the dev MQTT broker on port $(MQTT_DEV_PORT), bridged to MQTT_UPSTREAM_HOST\n"
	@printf "  make mqtt-test          (Re)start the test MQTT broker on port $(MQTT_TEST_PORT) with the IR simulator\n"
	@printf "  make capture-mqtt       Cache the bridged IR emitters into $(MQTT_CACHE_FILE)\n"
	@printf "  make refresh-seed       Refresh the committed seed from $(DEV_CONTAINER)\n"

$(VENV_DIR)/.deps-installed: requirements_dev.txt requirements_test.txt
	rm -rf $(VENV_DIR)
	python3 -m venv $(VENV_DIR)
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements_dev.txt -r requirements_test.txt
	$(PYTHON) -m playwright install chromium
	@touch $@

install: $(VENV_DIR)/.deps-installed

setup: install setup-dev setup-test

setup-dev: install
	@test -d $(SEED_DIR) || (echo "Missing seed at $(SEED_DIR). Run make refresh-seed after creating $(DEV_CONTAINER)." && exit 1)
	$(PYTHON) scripts/homeassistant_seed.py sync --seed $(SEED_DIR) --target $(DEV_CONFIG_DIR) --clean
	$(PYTHON) scripts/homeassistant_seed.py patch-broadlink --target $(DEV_CONFIG_DIR) --rm4-mini-ip "$(BROADLINK_RM4_MINI_IP)" --rm4-pro-ip "$(BROADLINK_RM4_PRO_IP)"
	$(PYTHON) scripts/homeassistant_seed.py patch-mqtt --target $(DEV_CONFIG_DIR) --broker $(MQTT_DEV_CONTAINER)

setup-test: install clean-test-state
	@test -d $(SEED_DIR) || (echo "Missing seed at $(SEED_DIR). Run make refresh-seed after creating $(DEV_CONTAINER)." && exit 1)
	$(PYTHON) scripts/homeassistant_seed.py sync --seed $(SEED_DIR) --target $(TEST_CONFIG_DIR) --clean
	$(PYTHON) scripts/homeassistant_seed.py patch-broadlink --target $(TEST_CONFIG_DIR) --rm4-mini-ip "$(BROADLINK_RM4_MINI_IP)" --rm4-pro-ip "$(BROADLINK_RM4_PRO_IP)"
	$(PYTHON) scripts/homeassistant_seed.py patch-mqtt --target $(TEST_CONFIG_DIR) --broker $(MQTT_TEST_CONTAINER)


setup_broadlink: install
	@test -n "$(BROADLINK_RM4_MINI_IP)$(BROADLINK_RM4_PRO_IP)" || (echo "Set BROADLINK_RM4_MINI_IP and/or BROADLINK_RM4_PRO_IP before running make setup_broadlink." && exit 1)
	$(MAKE) stop-dev
	@test -d $(SEED_DIR) || (echo "Missing seed at $(SEED_DIR). Run make refresh-seed after creating $(DEV_CONTAINER)." && exit 1)
	$(PYTHON) scripts/homeassistant_seed.py sync --seed $(SEED_DIR) --target $(DEV_CONFIG_DIR) --clean
	$(PYTHON) scripts/homeassistant_seed.py patch-broadlink --target $(DEV_CONFIG_DIR) --rm4-mini-ip "$(BROADLINK_RM4_MINI_IP)" --rm4-pro-ip "$(BROADLINK_RM4_PRO_IP)"
	$(PYTHON) scripts/homeassistant_seed.py patch-mqtt --target $(DEV_CONFIG_DIR) --broker $(MQTT_DEV_CONTAINER)

stop-dev:
	@if [ -n "$$(docker ps -aq -f name=^/$(DEV_CONTAINER)$$)" ]; then docker rm -f $(DEV_CONTAINER); fi

stop-test:
	@if [ -n "$$(docker ps -aq -f name=^/$(TEST_CONTAINER)$$)" ]; then docker rm -f $(TEST_CONTAINER); fi

stop-mqtt-dev:
	@if [ -n "$$(docker ps -aq -f name=^/$(MQTT_SIM_DEV_CONTAINER)$$)" ]; then docker rm -f $(MQTT_SIM_DEV_CONTAINER); fi
	@if [ -n "$$(docker ps -aq -f name=^/$(MQTT_DEV_CONTAINER)$$)" ]; then docker rm -f $(MQTT_DEV_CONTAINER); fi

stop-mqtt-test:
	@if [ -n "$$(docker ps -aq -f name=^/$(MQTT_SIM_TEST_CONTAINER)$$)" ]; then docker rm -f $(MQTT_SIM_TEST_CONTAINER); fi
	@if [ -n "$$(docker ps -aq -f name=^/$(MQTT_TEST_CONTAINER)$$)" ]; then docker rm -f $(MQTT_TEST_CONTAINER); fi

# Only reads Zigbee2MQTT's retained device list upstream; never publishes there.
mqtt-dev: install stop-mqtt-dev
	@mkdir -p $(MQTT_DEV_DIR)
	@docker network inspect $(DEV_NETWORK) >/dev/null 2>&1 || docker network create $(DEV_NETWORK) >/dev/null
	@: > $(MQTT_DEV_DIR)/upstream_devices.json
	@if [ -n "$(MQTT_UPSTREAM_HOST)" ]; then \
		docker run --rm $(MQTT_IMAGE) mosquitto_sub -h $(MQTT_UPSTREAM_HOST) -p $(MQTT_UPSTREAM_PORT) \
		  -t '$(Z2M_BASE_TOPIC)/bridge/devices' -C 1 -W 10 > $(MQTT_DEV_DIR)/upstream_devices.json \
		  || echo "Warning: could not read $(Z2M_BASE_TOPIC)/bridge/devices from $(MQTT_UPSTREAM_HOST):$(MQTT_UPSTREAM_PORT)"; \
	fi
	$(PYTHON) scripts/mqtt_dev.py broker-config --output $(MQTT_DEV_DIR)/mosquitto.conf \
	  --upstream-host "$(MQTT_UPSTREAM_HOST)" --upstream-port $(MQTT_UPSTREAM_PORT) \
	  --base-topic "$(Z2M_BASE_TOPIC)" --devices-json $(MQTT_DEV_DIR)/upstream_devices.json \
	  --only "$(Z2M_IR_DEVICES)"
	docker run -d \
	  --name $(MQTT_DEV_CONTAINER) \
	  --network $(DEV_NETWORK) \
	  --restart=unless-stopped \
	  -v "$(CURDIR)/$(MQTT_DEV_DIR):/mosquitto/config:ro" \
	  -p 127.0.0.1:$(MQTT_DEV_PORT):1883 \
	  $(MQTT_IMAGE)
	@if ! grep -q "^connection " $(MQTT_DEV_DIR)/mosquitto.conf; then \
		$(MAKE) --no-print-directory mqtt-sim-dev; \
	fi

mqtt-sim-dev:
	$(call start_mqtt_simulator,$(MQTT_SIM_DEV_CONTAINER),$(DEV_NETWORK),$(MQTT_DEV_CONTAINER))

# Cache the IR emitters currently bridged into mqtt-dev (names/IEEE anonymized
# unless MQTT_CAPTURE_ARGS=--keep-identity).
capture-mqtt: install
	@test -n "$$(docker ps -q -f name=^/$(MQTT_DEV_CONTAINER)$$)" || (echo "$(MQTT_DEV_CONTAINER) is not running; run make dev first." && exit 1)
	docker exec $(MQTT_DEV_CONTAINER) mosquitto_sub -t 'homeassistant/#' -v -W 3 > $(MQTT_DEV_DIR)/discovery_dump.txt || true
	docker exec $(MQTT_DEV_CONTAINER) mosquitto_sub -t '$(Z2M_BASE_TOPIC)/bridge/devices' -C 1 -W 3 > $(MQTT_DEV_DIR)/bridged_devices.json || true
	$(PYTHON) scripts/mqtt_dev.py capture --discovery-dump $(MQTT_DEV_DIR)/discovery_dump.txt \
	  --devices-json $(MQTT_DEV_DIR)/bridged_devices.json --output $(MQTT_CACHE_FILE) \
	  --base-topic "$(Z2M_BASE_TOPIC)" --only "$(Z2M_IR_DEVICES)" $(MQTT_CAPTURE_ARGS)

mqtt-test: install stop-mqtt-test
	@mkdir -p $(MQTT_TEST_DIR)
	@docker network inspect $(TEST_NETWORK) >/dev/null 2>&1 || docker network create $(TEST_NETWORK) >/dev/null
	$(PYTHON) scripts/mqtt_dev.py broker-config --output $(MQTT_TEST_DIR)/mosquitto.conf
	docker run -d \
	  --name $(MQTT_TEST_CONTAINER) \
	  --network $(TEST_NETWORK) \
	  --restart=no \
	  -v "$(CURDIR)/$(MQTT_TEST_DIR):/mosquitto/config:ro" \
	  -p 127.0.0.1:$(MQTT_TEST_PORT):1883 \
	  $(MQTT_IMAGE)
	$(call start_mqtt_simulator,$(MQTT_SIM_TEST_CONTAINER),$(TEST_NETWORK),$(MQTT_TEST_CONTAINER))

hass-dev: install
	$(MAKE) stop-dev
	$(MAKE) setup-dev
	$(MAKE) mqtt-dev
	docker run -d \
	  --name $(DEV_CONTAINER) \
	  --network $(DEV_NETWORK) \
	  -v "$(CURDIR)/$(DEV_CONFIG_DIR):/config" \
	  -v "$(CURDIR)/custom_components:$(CUSTOM_COMPONENTS_CONTAINER_DIR):ro" \
	  --privileged \
	  --restart=unless-stopped \
	  -e TZ=$(TZ) \
	  -e LANG=$(LANG) \
	  -e WHISPEER_TEST_MODE=$(WHISPEER_TEST_MODE) \
	  -p 127.0.0.1:$(DEV_PORT):8123 \
	  $(HA_IMAGE)

hass-test: install
	$(MAKE) stop-test
	$(MAKE) setup-test
	$(MAKE) mqtt-test
	docker run -d \
	  --name $(TEST_CONTAINER) \
	  --network $(TEST_NETWORK) \
	  -v "$(CURDIR)/$(TEST_CONFIG_DIR):/config" \
	  -v "$(CURDIR)/custom_components:$(CUSTOM_COMPONENTS_CONTAINER_DIR):ro" \
	  --privileged \
	  --restart=no \
	  -e TZ=$(TZ) \
	  -e LANG=$(LANG) \
	  -e WHISPEER_TEST_MODE=$(WHISPEER_TEST_MODE) \
	  -p 127.0.0.1:$(TEST_PORT):8123 \
	  $(HA_IMAGE)

wait-dev: install
	$(PYTHON) scripts/wait_for_homeassistant.py --base-url http://localhost:$(DEV_PORT) --container-name $(DEV_CONTAINER)

configure-dev-runtime: install
	WHISPEER_BASE_URL=http://localhost:$(DEV_PORT) \
	WHISPEER_WS_URL=ws://localhost:$(DEV_PORT)/api/websocket \
	WHISPEER_CONTAINER_NAME=$(DEV_CONTAINER) \
	WHISPEER_TIMEOUT_MS=$(WHISPEER_TIMEOUT_MS) \
	$(PYTHON) scripts/configure_dev_ble_dummy.py

wait-test: install
	$(PYTHON) scripts/wait_for_homeassistant.py --base-url http://localhost:$(TEST_PORT) --container-name $(TEST_CONTAINER)

dev: install
	$(MAKE) hass-dev
	$(MAKE) wait-dev
	$(MAKE) configure-dev-runtime

r: install
	@if [ -n "$$(docker ps -aq -f name=^/$(DEV_CONTAINER)$$)" ]; then \
		docker restart $(DEV_CONTAINER); \
	else \
		$(MAKE) hass-dev; \
	fi
	$(MAKE) wait-dev
	$(MAKE) configure-dev-runtime

l:
	@docker logs -f $(DEV_CONTAINER)

clean-test-state:
	rm -f .pytest-cache/whispeer-storage-state.json

test_backend: install
	WHISPEER_LIVE_REPORT=1 \
	$(PYTHON) -m pytest $(BACKEND_PYTEST_TARGETS) -m "$(BACKEND_MARK_EXPR)" -q -s -rs $(PYTEST_ARGS)

test_frontend_run: install
	WHISPEER_BASE_URL=http://localhost:$(TEST_PORT) \
	WHISPEER_WS_URL=ws://localhost:$(TEST_PORT)/api/websocket \
	WHISPEER_CONTAINER_NAME=$(TEST_CONTAINER) \
	WHISPEER_BROWSER=$(WHISPEER_BROWSER) \
	WHISPEER_HEADED=$(EFFECTIVE_WHISPEER_HEADED) \
	WHISPEER_SLOWMO_MS=$(EFFECTIVE_WHISPEER_SLOWMO_MS) \
	WHISPEER_TIMEOUT_MS=$(WHISPEER_TIMEOUT_MS) \
	WHISPEER_STEP_DELAY_MS=$(WHISPEER_STEP_DELAY_MS) \
	WHISPEER_E2E_START_AT="$(WHISPEER_E2E_START_AT)" \
	WHISPEER_E2E_STOP_AFTER="$(WHISPEER_E2E_STOP_AFTER)" \
	WHISPEER_PRESERVE_STATE=$(WHISPEER_PRESERVE_STATE) \
	WHISPEER_LIVE_REPORT=1 \
	$(PYTHON) -m pytest $(FRONTEND_PYTEST_TARGETS) -m "$(FRONTEND_MARK_EXPR)" -q -s -rs $(PYTEST_ARGS)

test_frontend: install
	$(MAKE) hass-test
	$(MAKE) wait-test
	$(MAKE) test_frontend_run PYTEST_ARGS='$(PYTEST_ARGS)' WHISPEER_PRESERVE_STATE=$(WHISPEER_PRESERVE_STATE)

test_frontend_dev: install
	$(MAKE) hass-dev
	$(MAKE) wait-dev
	$(MAKE) configure-dev-runtime
	WHISPEER_BASE_URL=http://localhost:$(DEV_PORT) \
	WHISPEER_WS_URL=ws://localhost:$(DEV_PORT)/api/websocket \
	WHISPEER_CONTAINER_NAME=$(DEV_CONTAINER) \
	WHISPEER_BROWSER=$(WHISPEER_BROWSER) \
	WHISPEER_HEADED=$(EFFECTIVE_WHISPEER_HEADED) \
	WHISPEER_SLOWMO_MS=$(EFFECTIVE_WHISPEER_SLOWMO_MS) \
	WHISPEER_TIMEOUT_MS=$(WHISPEER_TIMEOUT_MS) \
	WHISPEER_STEP_DELAY_MS=$(WHISPEER_STEP_DELAY_MS) \
	WHISPEER_E2E_START_AT="$(WHISPEER_E2E_START_AT)" \
	WHISPEER_E2E_STOP_AFTER="$(WHISPEER_E2E_STOP_AFTER)" \
	WHISPEER_PRESERVE_STATE=1 \
	WHISPEER_LIVE_REPORT=1 \
	$(PYTHON) -m pytest $(FRONTEND_PYTEST_TARGETS) -m "$(FRONTEND_MARK_EXPR)" -q -s -rs $(PYTEST_ARGS)

test: install
	@headless=0; \
	human=0; \
	for arg in $(MAKECMDGOALS) $(MAKEFLAGS); do \
	  if [ "$$arg" = "--headless" ]; then headless=1; fi; \
	  if [ "$$arg" = "--human" ]; then human=1; fi; \
	done; \
	if [ "$$headless" = "1" ]; then \
	  $(MAKE) hass-test; \
	  $(MAKE) wait-test; \
	  $(MAKE) test_backend PYTEST_ARGS='$(PYTEST_ARGS)' WHISPEER_HEADED=0; \
	  $(MAKE) test_frontend_run PYTEST_ARGS='$(PYTEST_ARGS)' WHISPEER_PRESERVE_STATE=0 WHISPEER_HEADED=0; \
	elif [ "$$human" = "1" ]; then \
	  $(MAKE) hass-test; \
	  $(MAKE) wait-test; \
	  $(MAKE) test_backend PYTEST_ARGS='$(PYTEST_ARGS)'; \
	  $(MAKE) test_frontend_run PYTEST_ARGS='$(PYTEST_ARGS)' WHISPEER_PRESERVE_STATE=0 WHISPEER_HEADED=1 WHISPEER_SLOWMO_MS=$(WHISPEER_HUMAN_SLOWMO_MS); \
	else \
	  $(MAKE) hass-test; \
	  $(MAKE) wait-test; \
	  $(MAKE) test_backend PYTEST_ARGS='$(PYTEST_ARGS)'; \
	  $(MAKE) test_frontend_run PYTEST_ARGS='$(PYTEST_ARGS)' WHISPEER_PRESERVE_STATE=0; \
	fi

refresh-seed:
	@test -n "$$(docker ps -aq -f name=^/$(DEV_CONTAINER)$$)" || (echo "Container $(DEV_CONTAINER) does not exist." && exit 1)
	@if [ -n "$$(docker ps -q -f name=^/$(DEV_CONTAINER)$$)" ]; then docker stop $(DEV_CONTAINER); fi
	rm -rf $(SEED_DIR)
	mkdir -p $(SEED_DIR)
	docker cp $(DEV_CONTAINER):/config/. $(SEED_DIR)/
	$(PYTHON) scripts/homeassistant_seed.py curate --target $(SEED_DIR)
