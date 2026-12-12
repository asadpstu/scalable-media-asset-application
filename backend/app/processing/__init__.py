"""Media processing (worker-side): FFmpeg/FFprobe/Pillow pipelines.

Modules: ``toolchain`` (commands), ``workload`` (process-group supervision and
scoped termination), ``tracking`` (durable stage lifecycle), ``frames`` and
``renditions`` (media operations), ``persistence`` (asset + lineage
registration) and ``pipeline`` (orchestration).
"""
