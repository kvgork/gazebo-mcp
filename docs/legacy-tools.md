# Legacy tools

The 69 `gazebo_*` tools are off by default. Set `GAZEBO_LEGACY_TOOLS=1` to add them
to the [30 lean tools](../README.md#tools). Prefer a lean tool where the last column
names one.

A `mock-only` tool returns `NOT_IMPLEMENTED` on a real backend, and its description
starts with `MOCK-ONLY`. It returns made-up data only with `GAZEBO_BACKEND=mock`.
The text below says what such a tool is named for. `works` means the tool is not
mock-only; it can still fail when something it needs is missing, such as a ROS 2 topic.

## Model management

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_list_models` | List the models in the simulation | works | `scene_list_models` |
| `gazebo_spawn_model` | Spawn a model from a URDF or SDF file or XML string | works | `scene_spawn` |
| `gazebo_delete_model` | Remove a model | works | `scene_remove` |
| `gazebo_get_model_state` | Read a model's pose and velocity (`null` if unknown) | works | `scene_get_state` |
| `gazebo_set_model_state` | Set a model's pose; a velocity is refused on modern Gazebo | works | `scene_set_state` (pose only) |
| `gazebo_apply_force` | Apply a force or torque to a model | works | `actuate_wrench` |

## Sensors

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_list_sensors` | List sensors, optionally by model or type | mock-only | `sensor_list` (sensor topics only) |
| `gazebo_get_sensor_data` | Get the latest data of a sensor | mock-only | `sensor_snapshot` |
| `gazebo_subscribe_sensor_stream` | Subscribe to a sensor topic and cache its data | works | `sensor_snapshot` |

## World

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_load_world` | Check a world file and say how to load it | works | `world_start` |
| `gazebo_save_world` | Save the current world to an SDF file | mock-only | `world_save` |
| `gazebo_get_world_properties` | Read physics settings and world properties | mock-only | `world_get_stats` |
| `gazebo_set_world_property` | Change a world property | mock-only | `world_set_physics` (step size and rate only) |
| `gazebo_set_gravity` | Set the gravity vector | mock-only |  |

## Simulation control

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_pause_simulation` | Pause physics | works | `world_pause` |
| `gazebo_unpause_simulation` | Resume physics | works | `world_resume` |
| `gazebo_reset_simulation` | Reset the simulation, without asking for confirmation | works | `world_reset` |
| `gazebo_set_simulation_speed` | Set the simulation speed | mock-only | `world_set_physics` (step size and rate only) |
| `gazebo_get_simulation_time` | Read simulation time and metrics | works | `world_get_stats` |
| `gazebo_get_simulation_status` | Read the overall simulation status | works | `world_get_stats` |
| `gazebo_list_worlds` | List the running Gazebo worlds | works |  |

## ROS 2

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_list_topics` | List ROS 2 topics with their message types | works | `sensor_list` (sensor topics only) |
| `gazebo_get_topic_info` | Read details of one ROS 2 topic | works | `sensor_list` (sensor topics only) |
| `gazebo_publish_twist` | Publish a velocity command (Twist) to drive a robot | works | `actuate_joint` (wheel joints, not a twist) |
| `gazebo_get_transform` | Look up the TF transform between two frames | works | `scene_get_state` (model poses only) |
| `gazebo_spawn_sdf` | Spawn a model from an SDF or URDF string | works | `scene_spawn` |
| `gazebo_get_joint_states` | Read the joint positions and velocities of a robot | works |  |

## Developer tools

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_add_debug_marker` | Add a visual debug marker | mock-only |  |
| `gazebo_clear_debug_markers` | Remove debug markers from the server's list | works |  |
| `gazebo_highlight_model` | Highlight a model | mock-only |  |
| `gazebo_launch_rviz` | Print the command and panel setup to start RViz2 | works |  |
| `gazebo_add_rviz_visualization` | Print how to add an RViz2 display for a topic | works |  |
| `gazebo_start_recording` | Start recording ROS 2 topics to a bag | mock-only | `world_start` (argument record_path) |
| `gazebo_stop_recording` | Stop the recording | mock-only | `world_stop` |
| `gazebo_playback_recording` | Play back a bag | mock-only | `world_replay` |
| `gazebo_save_snapshot` | Save model states under a name | mock-only | `world_save` |
| `gazebo_restore_snapshot` | Restore a saved snapshot | mock-only |  |
| `gazebo_profile_simulation` | Profile simulation performance | mock-only | `world_get_stats` |
| `gazebo_identify_bottlenecks` | List performance bottlenecks | mock-only |  |

## Multi-robot

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_spawn_robot_fleet` | Spawn several robots in a formation | mock-only | `scene_spawn`, one call per robot |
| `gazebo_get_fleet_status` | Read the status of a fleet | mock-only | `world_step_observe` |
| `gazebo_send_fleet_command` | Send a command to a fleet | mock-only | `actuate_joint` (wheel joints, not a twist) |
| `gazebo_apply_swarm_behavior` | Apply a swarm behavior | mock-only |  |
| `gazebo_visualize_robot_network` | Draw the fleet's network as markers | mock-only |  |
| `gazebo_enable_multi_robot_collision_avoidance` | Switch collision avoidance between robots | mock-only |  |

## Advanced sensors

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_fuse_sensor_data` | Combine data of several sensors | mock-only |  |
| `gazebo_visualize_sensor_data` | Draw sensor data as markers | mock-only |  |
| `gazebo_process_sensor_data` | Filter or process sensor data | mock-only |  |
| `gazebo_calibrate_sensor` | Calibrate a sensor | mock-only |  |
| `gazebo_monitor_sensor_health` | Report data rate, latency and dropouts | mock-only |  |
| `gazebo_record_sensor_stream` | Record sensor topics | mock-only |  |
| `gazebo_detect_objects_in_view` | Detect objects in a camera image | mock-only |  |
| `gazebo_segment_camera_image` | Segment a camera image | mock-only |  |

## SLAM and mapping

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_start_slam` | Start a SLAM session | mock-only |  |
| `gazebo_save_slam_map` | Save the SLAM map | mock-only |  |
| `gazebo_load_slam_map` | Load a saved map | mock-only |  |
| `gazebo_localize_robot` | Localize a robot in a map | mock-only |  |
| `gazebo_get_localization_quality` | Report how good the localization is | mock-only |  |
| `gazebo_detect_loop_closure` | Detect loop closures | mock-only |  |

## Navigation (Nav2)

| Tool | What it does | Real Gazebo | Use instead |
|------|--------------|-------------|-------------|
| `gazebo_initialize_nav2` | Start the Nav2 stack | mock-only |  |
| `gazebo_send_nav_goal` | Send a navigation goal | mock-only |  |
| `gazebo_cancel_nav_goal` | Cancel a navigation goal | mock-only |  |
| `gazebo_get_nav_status` | Read the navigation status | mock-only |  |
| `gazebo_plan_path` | Plan a path without driving it | mock-only |  |
| `gazebo_visualize_path` | Draw a planned path as markers | mock-only |  |
| `gazebo_create_occupancy_map` | Make an occupancy grid of the world | mock-only |  |
| `gazebo_update_costmap` | Change costmap regions | mock-only |  |
| `gazebo_follow_waypoints` | Drive along waypoints | mock-only |  |
| `gazebo_plan_coverage_path` | Plan a path that covers an area | mock-only |  |
