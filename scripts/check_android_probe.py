"""检查验证包中 Android 和 Chaquopy 两层归档的 64 位原生库。"""
import io
import struct
import sys
import zipfile
from pathlib import Path


def native_libraries(archive, prefix=""):
    for name in archive.namelist():
        if name.endswith(".imy"):
            with zipfile.ZipFile(io.BytesIO(archive.read(name))) as inner:
                yield from native_libraries(inner, name + "/")
        elif name.endswith(".so"):
            yield prefix + name, archive.read(name)


def check_apk(apk):
    counts = {183: 0, 62: 0}  # ELF 的 ARM64 和 x86_64 机器编号
    with zipfile.ZipFile(apk) as archive:
        for name, data in native_libraries(archive):
            if data[:6] != b"\x7fELF\x02\x01":
                raise ValueError(f"非预期的原生库格式 {name}")
            machine = struct.unpack_from("<H", data, 18)[0]
            counts[machine] += 1
            offset = struct.unpack_from("<Q", data, 32)[0]
            stride, count = struct.unpack_from("<HH", data, 54)
            for index in range(count):
                header = struct.unpack_from("<IIQQQQQQ", data, offset + index * stride)
                if header[0] != 1:  # 只看 PT_LOAD 可加载段
                    continue
                if header[-1] < 16384 or (header[2] - header[3]) % 16384:
                    if machine == 183:
                        raise ValueError(f"ARM64 加载段不满足 16 KB 对齐 {name}")
                    print(f"仅供 4 KB 模拟器测试 {name}")
                    break
        for directory, machine in (("arm64-v8a", 183), ("x86_64", 62)):
            if any(n.startswith(f"lib/{directory}/") for n in archive.namelist()) and not counts[machine]:
                raise ValueError(f"未找到 {directory} 原生库")
    if not sum(counts.values()):
        raise ValueError("验证包不含原生库")
    print(f"已检查 ARM64 {counts[183]} 个库，x86_64 {counts[62]} 个库")


if __name__ == "__main__":
    check_apk(Path(sys.argv[1]))
