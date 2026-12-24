# Gazebo MCP Tests

Comprehensive test suite for the Gazebo MCP server.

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

They need the `full` pixi environment. The v0.4.0 files are
`test_v040_live_honesty.py`, `test_v040_live_loop.py` and
`test_v040_live_lifecycle.py` in `tests/integration/`. The loop and lifecycle
files use `worlds/v040_test.sdf`. Their helpers are in `live_gz.py`, and
`test_v040_negative_control.py` (part of the mock suite) checks that mock results
do not pass as real ones.

Run one file at a time with this wrapper. It isolates the simulator and caps its
memory:

```bash
GZ_PARTITION=<unique> ROS_DOMAIN_ID=<1..100> ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST \
  systemd-run --user --scope -q -p MemoryMax=6G -p MemoryHigh=5G -p MemorySwapMax=0 -- \
  pixi run -e full pytest --with-gazebo -m gazebo -q <file> --timeout=120
```

## Test Markers

Tests are marked with these pytest markers:

- `@pytest.mark.ros2` - Requires ROS2 to be sourced
- `@pytest.mark.gazebo` - Requires Gazebo to be running
- `@pytest.mark.slow` - Takes > 1 second to run

## Troubleshooting

### "No module named rclpy"

ROS2 is not sourced. Run:
```bash
source /opt/ros/humble/setup.bash
```

### "Gazebo not available" errors

Gazebo is not running, or runs in another `GZ_PARTITION`.

### Test timeouts

Some tests may timeout if:
- Gazebo is slow to start (increase timeout in test)
- System is under heavy load
- Network issues with ROS2 daemon

### Import errors

Make sure you're in the project root and the source directory is in PYTHONPATH:
```bash
cd <path_to_gazebo_mcp_package>
export PYTHONPATH=$PYTHONPATH:$(pwd)/src
pytest tests/ -v
```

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

For Gazebo tests in CI, you'll need:
1. ROS2 Humble/Jazzy installed
2. Gazebo Harmonic installed
3. Virtual display (Xvfb) for headless Gazebo
