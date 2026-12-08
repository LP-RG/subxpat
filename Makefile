# settings

PY := python3.15
ENV_NAME := .venv
DELETION_DELAY ?= 10

# optional QBF solvers, each installed by `make install <solver>` (or by `make setup all`)
SOLVERS := cqesto cqesto-cadical qfun qfun-cadical

# computed

ACTIV_ENV := . $(ENV_NAME)/bin/activate
SETUP := ENV_NAME='$(ENV_NAME)' PY='$(PY)' bash setup/deps.sh

.PHONY: help activate py_init py_dep setup macos all install $(SOLVERS) rm_data rm_cache rm_temp rm_pyenv rm_deps clean clean-all

# includes
-include *.mk

# actions

help:
	$(PY) main.py -h

activate:
	# warning: will not work (limitation of `make`), you need to run it manually
	$(ACTIV_ENV)

py_init:
	@$(SETUP) --python-init

py_dep: py_init
	@$(SETUP) --python-dep

yosys_dlls:
	@echo "\n[[ compiling custom dlls for yosys ]]"
	bash setup/dlls.sh

setup: py_init py_dep yosys_dlls

macos: setup
	@$(SETUP) --macos

all: setup
	@$(SETUP) --all

# `make install <solver>` builds one of the optional QBF solvers (see SOLVERS above)
install:
	@test -n '$(filter-out $@,$(MAKECMDGOALS))' || { echo 'usage: make install <$(SOLVERS)>' >&2; exit 2; }
	@$(SETUP) --solver $(filter-out $@,$(MAKECMDGOALS))

# the solver names are arguments to `install`, never targets of their own
$(SOLVERS):
	@case " $(MAKECMDGOALS) " in \
	  *" install "*) ;; \
	  *) echo "error: '$@' only installs as 'make install $@'" >&2; exit 2 ;; \
	esac

rm_data:
	@echo "\n[[ deleting all final and intermediary data (output/) ]]\n[[ !! YOU HAVE $(DELETION_DELAY) SECONDS TO CANCEL THIS OPERATION !! ]]"
	@sleep $(DELETION_DELAY)
	rm -rf output/

rm_cache:
	@echo "\n[[ removing all pycache folders ]]"
	find . -name __pycache__ -prune -print -exec rm -rf {} \;

rm_temp:
	@echo "\n[[ removing generated temporary files ]]"
	rm -f .history_sta

rm_pyenv:
	@case '$(ENV_NAME)' in .|..|/*|*/*) echo "error: invalid ENV_NAME '$(ENV_NAME)'" >&2; exit 1 ;; esac
	@echo "\n[[ removing the virtual python environment (.venv/) ]]\n[[ !! YOU HAVE $(DELETION_DELAY) SECONDS TO CANCEL THIS OPERATION !! ]]"
	@sleep $(DELETION_DELAY)
	rm -rf '$(ENV_NAME)'

rm_deps:
	@echo "\n[[ removing the locally built dependencies (.deps/) ]]\n[[ !! YOU HAVE $(DELETION_DELAY) SECONDS TO CANCEL THIS OPERATION !! ]]"
	@sleep $(DELETION_DELAY)
	rm -rf .deps

clean: rm_cache rm_temp

clean-all: rm_pyenv rm_data rm_deps clean
