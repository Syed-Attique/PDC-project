CC      := clang
CFLAGS  := -g -O1 -fno-omit-frame-pointer
ASAN    := -fsanitize=address

BUILD   := build
TARGET  := target/fzimg.c

.PHONY: all target inputs verify libfuzzer-check clean

all: target inputs

# Plain ASan build of the target + a main() to replay single files (crash triage)
target: $(BUILD)/fzimg_repro

$(BUILD)/fzimg_repro: $(TARGET) target/repro_main.c | $(BUILD)
	$(CC) $(CFLAGS) $(ASAN) $^ -o $@

# Seeds (fuzzer starting corpus) + proof-of-concept crash files
inputs:
	python3 target/gen_inputs.py $(BUILD)

# Sanity check: seeds must NOT crash, every PoC MUST crash
verify: all
	@for f in $(BUILD)/seeds/*; do \
	  ./$(BUILD)/fzimg_repro $$f >/dev/null 2>&1 && echo "PASS seed ok     $$f" || echo "FAIL seed crashed $$f"; done
	@for f in $(BUILD)/pocs/*; do \
	  bug=$$(./$(BUILD)/fzimg_repro $$f 2>&1 | grep -o 'AddressSanitizer: [a-z-]*' | head -1); \
	  [ -n "$$bug" ] && echo "PASS crashes     $$f -> $$bug" || echo "FAIL no crash    $$f"; done

# Reference check with clang's built-in libFuzzer: proves the bugs are findable
$(BUILD)/fzimg_libfuzzer: $(TARGET) | $(BUILD)
	$(CC) $(CFLAGS) -fsanitize=fuzzer,address $^ -o $@

libfuzzer-check: $(BUILD)/fzimg_libfuzzer inputs

$(BUILD):
	mkdir -p $@

clean:
	rm -rf $(BUILD)
