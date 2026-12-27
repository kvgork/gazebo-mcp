# Gazebo MCP Tests

The tests of the Gazebo MCP server.

## Test Structure

```
tests/
├── conftest.py      # fixtures; forces the mock backend
├── unit/            # unit tests
├── integration/     # MCP surface, mock-backend and live tests
├── fixtures/gz/     # output captured from a real gz, fed to the parsers
└── README.md        # this file
```

## Running Tests

### Mock suite (no Gazebo needed)

```bash
pixi run -e dev pytest -q -m "not gazebo"
```

`conftest.py` forces `GAZEBO_BACKEND=mock` for every test that is not marked
`gazebo`, unsets the tool-surface variables and hides `gz`
(`gz_cli.gz_bin()` returns `None`). A mock test that tries to run a real `gz`
process fails.

Parser tests use only the captures in `tests/fixtures/gz/`; do not write gz output
by hand.

### Live tests

They need the `full` pixi environment (`pixi install -e full`). List the files with
`git grep -lE '^pytestmark.*gazebo|^ *@pytest.mark.gazebo' -- 'tests/*.py'`. Those in
`tests/integration/` start their own Gazebo; `test_v040_live_*.py` and
`test_demos_live.py` share the helpers in `live_gz.py`. `tests/test_integration.py`
needs a Gazebo and a bridge that already run. `test_v040_negative_control.py` (part of the mock suite) checks that
mock results do not pass as real ones.

Run one file at a time with this wrapper. It isolates the simulator and caps its
memory:

```bash
GZ_PARTITION=<unique> ROS_DOMAIN_ID=<1..100> ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST \
  systemd-run --user --scope -q -p MemoryMax=6G -p MemoryHigh=5G -p MemorySwapMax=0 -- \
  pixi run -e full pytest --with-gazebo -m gazebo -q <file> --timeout=120
```

The demo tests take longer: use `--timeout=300` for `test_demos_live.py`. That file
took 13 minutes on a busy machine.

- Stop a `gz` that you started by hand with SIGTERM, not SIGKILL: stale gz-transport
  state can block the next start.
- Headless cameras need a GPU or software GL.

## Test Markers

Tests are marked with these pytest markers:

- `@pytest.mark.ros2` - Requires ROS2; skipped unless you pass `--with-ros2`
- `@pytest.mark.gazebo` - Requires Gazebo; skipped unless you pass `--with-gazebo`
- `@pytest.mark.slow` - Takes > 1 second to run

## Troubleshooting

### "No module named rclpy"

The test did not run in a pixi environment. Use `pixi run -e dev` (mock suite) or
`pixi run -e full` (live tests).

### "Gazebo not available" errors

Gazebo is not running, or runs in another `GZ_PARTITION`.

### Test timeouts

A slow or loaded machine can need a higher `--timeout`.

## Adding New Tests

### Unit Test Template

```python
def test_my_feature():
    """Test description."""
    from gazebo_mcp.utils.validators import validate_something

    # Test:
    result = validate_something(valid_input)
    assert result == expected_output

    # Test error case:
    with pytest.raises(InvalidParameterError):
        validate_something(invalid_input)
```

### Integration Test Template

```python
@pytest.mark.gazebo
def test_my_integration(gazebo_available):
    """Test description."""
    if not gazebo_available:
        pytest.skip("Gazebo not available")

    from gazebo_mcp.bridge import ConnectionManager, GazeboBridgeNode

    manager = ConnectionManager()
    try:
        manager.connect(timeout=10.0)
        bridge = GazeboBridgeNode(manager.get_node())

        # Test something...

    finally:
        manager.disconnect()
```

## Continuous Integration

CI runs the mock suite (`.github/workflows/ci.yml`). Live tests are not run in CI.
