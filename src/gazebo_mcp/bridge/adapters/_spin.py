"""One lock for all adapters that spin rclpy's global executor.

rclpy raises "Executor is already spinning" when two threads (for example two
HTTP sessions) spin it at once, so every adapter must take the same lock.
"""

import threading

SPIN_LOCK = threading.Lock()
