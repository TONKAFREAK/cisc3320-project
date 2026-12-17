"""HW6: a block filesystem with an image-backed superblock, bitmaps and inodes."""

import argparse
import os
import shlex
import struct
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


BLOCK_SIZE = 256
DIRECT = 10
POINTERS = struct.Struct("<64I")
MAX_FILE_SIZE = (DIRECT + POINTERS.size // 4) * BLOCK_SIZE
SUPER = struct.Struct("<8sIII")
MAGIC = b"CISCFS1\0"
INODE = struct.Struct("<B3xI11I12x")
DIRENT = struct.Struct("<I60s")
FILE, DIRECTORY = 1, 2


class DiskError(ValueError):
    pass


class MissingPath(DiskError):
    pass


def blocks_for(size):
    return (size + BLOCK_SIZE - 1) // BLOCK_SIZE


@dataclass(frozen=True)
class Layout:
    blocks: int
    inodes: int

    @property
    def inode_bitmap(self):
        return (1 + blocks_for((self.blocks + 7) // 8)) * BLOCK_SIZE

    @property
    def inode_table(self):
        return self.inode_bitmap + blocks_for((self.inodes + 7) // 8) * BLOCK_SIZE

    @property
    def first_data(self):
        return self.inode_table // BLOCK_SIZE + blocks_for(self.inodes * INODE.size)


class ToyFS:
    def __init__(self, blocks=256, inodes=128):
        self.layout = Layout(blocks, inodes)
        if inodes < 1 or blocks <= self.layout.first_data:
            raise DiskError("disk geometry must leave room for the root and data blocks")
        self.disk = bytearray(blocks * BLOCK_SIZE)
        SUPER.pack_into(self.disk, 0, MAGIC, BLOCK_SIZE, blocks, inodes)
        for block in range(self.layout.first_data):
            self._bit(BLOCK_SIZE, block, True)
        self._bit(self.layout.inode_bitmap, 0, True)
        self._set_inode(0, DIRECTORY, 0, [])

    def _bit(self, start, index, value=None):
        byte = start + index // 8
        mask = 1 << (index % 8)
        if value is None:
            return bool(self.disk[byte] & mask)
        if value:
            self.disk[byte] |= mask
        else:
            self.disk[byte] &= ~mask

    def _claim(self, bitmap, start, end, error):
        for index in range(start, end):
            if not self._bit(bitmap, index):
                self._bit(bitmap, index, True)
                return index
        raise DiskError(error)

    def _set_inode(self, index, kind, size, direct, indirect=0):
        padded = direct + [0] * (DIRECT - len(direct))
        INODE.pack_into(self.disk, self.layout.inode_table + index * INODE.size,
                        kind, size, *padded, indirect)

    def _inode(self, index):
        return INODE.unpack_from(self.disk, self.layout.inode_table + index * INODE.size)

    def _block_numbers(self, inode):
        _, size, *pointers = inode
        direct, indirect = pointers[:DIRECT], pointers[DIRECT]
        needed = blocks_for(size)
        blocks = direct[:needed]
        if needed > DIRECT:
            self._validate_block(indirect)
            entries = POINTERS.unpack_from(self.disk, indirect * BLOCK_SIZE)
            blocks.extend(entries[:needed - DIRECT])
            if any(entries[needed - DIRECT:]):
                raise DiskError("unused indirect pointer is set")
        elif indirect or any(direct[needed:]):
            raise DiskError("unused inode pointer is set")
        for block in blocks:
            self._validate_block(block)
        return blocks, indirect

    def _validate_block(self, block):
        if not self.layout.first_data <= block < self.layout.blocks:
            raise DiskError(f"invalid data block {block}")
        if not self._bit(BLOCK_SIZE, block):
            raise DiskError(f"referenced block {block} is marked free")

    def _read(self, inode):
        blocks, _ = self._block_numbers(inode)
        data = b"".join(self.disk[block * BLOCK_SIZE:(block + 1) * BLOCK_SIZE] for block in blocks)
        return data[:inode[1]]

    def _clear(self, inode):
        blocks, indirect = self._block_numbers(inode)
        if indirect:
            blocks.append(indirect)
        for block in blocks:
            self._bit(BLOCK_SIZE, block, False)
            self.disk[block * BLOCK_SIZE:(block + 1) * BLOCK_SIZE] = bytes(BLOCK_SIZE)

    def _replace(self, index, kind, data):
        if len(data) > MAX_FILE_SIZE:
            raise DiskError(f"file too large: limit is {MAX_FILE_SIZE} bytes")
        self._clear(self._inode(index))
        blocks = []
        for offset in range(0, len(data), BLOCK_SIZE):
            block = self._claim(BLOCK_SIZE, self.layout.first_data, self.layout.blocks, "disk full")
            piece = data[offset:offset + BLOCK_SIZE]
            self.disk[block * BLOCK_SIZE:(block + 1) * BLOCK_SIZE] = piece.ljust(BLOCK_SIZE, b"\0")
            blocks.append(block)
        indirect = 0
        if len(blocks) > DIRECT:
            indirect = self._claim(BLOCK_SIZE, self.layout.first_data, self.layout.blocks, "disk full")
            remaining = blocks[DIRECT:]
            POINTERS.pack_into(self.disk, indirect * BLOCK_SIZE, *remaining, *([0] * (64 - len(remaining))))
        self._set_inode(index, kind, len(data), blocks[:DIRECT], indirect)

    @contextmanager
    def _change(self):
        original = self.disk[:]
        try:
            yield
        except BaseException:
            self.disk[:] = original
            raise

    @staticmethod
    def _name(name):
        encoded = name.encode("utf-8")
        if name in {"", ".", ".."} or "/" in name or b"\0" in encoded or len(encoded) > 60:
            raise DiskError(f"invalid name: {name!r}")
        return encoded

    def _parts(self, path):
        if not path.startswith("/"):
            raise DiskError("expected an absolute path")
        parts = [part for part in path.split("/") if part]
        for part in parts:
            self._name(part)
        return parts

    def _directory(self, index):
        inode = self._inode(index)
        if inode[0] != DIRECTORY:
            raise DiskError("not a directory")
        if inode[1] % DIRENT.size:
            raise DiskError("invalid directory size")
        return {name.rstrip(b"\0").decode("utf-8"): number
                for number, name in DIRENT.iter_unpack(self._read(inode))}

    def _write_directory(self, index, entries):
        data = b"".join(DIRENT.pack(number, self._name(name)) for name, number in entries.items())
        self._replace(index, DIRECTORY, data)

    def _lookup(self, parts):
        index = 0
        for part in parts:
            try:
                index = self._directory(index)[part]
            except KeyError:
                raise MissingPath(f"not found: /{'/'.join(parts)}") from None
        return index

    def _parent(self, path):
        parts = self._parts(path)
        if not parts:
            raise DiskError("operation requires a path below /")
        parent = self._lookup(parts[:-1])
        return parent, self._directory(parent), parts[-1]

    def mkdir(self, path):
        if not self._parts(path):
            raise DiskError("already exists: /")
        parent, entries, name = self._parent(path)
        if name in entries:
            raise DiskError(f"already exists: {path}")
        with self._change():
            index = self._claim(self.layout.inode_bitmap, 1, self.layout.inodes, "no free inodes")
            self._set_inode(index, DIRECTORY, 0, [])
            entries[name] = index
            self._write_directory(parent, entries)

    def ls(self, path):
        return sorted(self._directory(self._lookup(self._parts(path))))

    def write(self, path, data):
        if not self._parts(path):
            raise DiskError("is a directory: /")
        if len(data) > MAX_FILE_SIZE:
            raise DiskError(f"file too large: limit is {MAX_FILE_SIZE} bytes")
        parent, entries, name = self._parent(path)
        with self._change():
            if name in entries:
                index = entries[name]
                if self._inode(index)[0] != FILE:
                    raise DiskError(f"is a directory: {path}")
            else:
                index = self._claim(self.layout.inode_bitmap, 1, self.layout.inodes, "no free inodes")
                entries[name] = index
                self._write_directory(parent, entries)
            self._replace(index, FILE, data)

    def cat(self, path):
        inode = self._inode(self._lookup(self._parts(path)))
        if inode[0] != FILE:
            raise DiskError(f"is a directory: {path}")
        return self._read(inode)

    def rm(self, path):
        parent, entries, name = self._parent(path)
        if name not in entries:
            raise MissingPath(f"not found: {path}")
        index = entries[name]
        inode = self._inode(index)
        if inode[0] == DIRECTORY and inode[1]:
            raise DiskError(f"directory not empty: {path}")
        with self._change():
            self._clear(inode)
            self._set_inode(index, 0, 0, [])
            self._bit(self.layout.inode_bitmap, index, False)
            del entries[name]
            self._write_directory(parent, entries)

    def stat(self, path):
        index = self._lookup(self._parts(path))
        inode = self._inode(index)
        blocks, indirect = self._block_numbers(inode)
        kind = "directory" if inode[0] == DIRECTORY else "file"
        return (f"{path}: inode={index} type={kind} size={inode[1]} "
                f"data_blocks={len(blocks)} indirect={'yes' if indirect else 'no'}")

    def fsstat(self):
        blocks = sum(self._bit(BLOCK_SIZE, block) for block in range(self.layout.blocks))
        inodes = sum(self._bit(self.layout.inode_bitmap, index) for index in range(self.layout.inodes))
        return (f"Blocks: {blocks}/{self.layout.blocks} used (size {BLOCK_SIZE}, "
                f"{self.layout.first_data} reserved); inodes: {inodes}/{self.layout.inodes} used")

    def check(self):
        """Walk references from the root and compare them with both bitmaps."""
        occupied = set(range(self.layout.first_data))
        reachable = set()
        pending = [0]
        while pending:
            index = pending.pop()
            if not 0 <= index < self.layout.inodes or not self._bit(self.layout.inode_bitmap, index):
                raise DiskError(f"invalid inode reference: {index}")
            if index in reachable:
                raise DiskError(f"inode {index} has multiple links or forms a cycle")
            reachable.add(index)
            inode = self._inode(index)
            if inode[0] not in {FILE, DIRECTORY} or inode[1] > MAX_FILE_SIZE:
                raise DiskError(f"invalid inode {index}")
            if index == 0 and inode[0] != DIRECTORY:
                raise DiskError("root inode must be a directory")
            blocks, indirect = self._block_numbers(inode)
            if indirect:
                blocks.append(indirect)
            for block in blocks:
                if block in occupied:
                    raise DiskError(f"block {block} is multiply referenced")
                occupied.add(block)
            if inode[0] == DIRECTORY:
                try:
                    entries = self._directory(index)
                    for name in entries:
                        self._name(name)
                except UnicodeError as error:
                    raise DiskError("invalid directory name encoding") from error
                if len(entries) * DIRENT.size != inode[1]:
                    raise DiskError("duplicate directory names")
                pending.extend(entries.values())
        if occupied != {block for block in range(self.layout.blocks) if self._bit(BLOCK_SIZE, block)}:
            raise DiskError("block bitmap disagrees with inode references")
        if reachable != {index for index in range(self.layout.inodes)
                         if self._bit(self.layout.inode_bitmap, index)}:
            raise DiskError("inode bitmap disagrees with directory references")
        return f"OK: {len(reachable)} reachable inodes, {len(occupied)} allocated blocks"

    def save(self, path):
        path = Path(path)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(self.disk)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @classmethod
    def load(cls, path):
        disk = bytearray(Path(path).read_bytes())
        if len(disk) < BLOCK_SIZE:
            raise DiskError("truncated disk image")
        magic, block_size, blocks, inodes = SUPER.unpack_from(disk)
        if magic != MAGIC or block_size != BLOCK_SIZE or len(disk) != blocks * block_size:
            raise DiskError("invalid disk image header or size")
        layout = Layout(blocks, inodes)
        if inodes < 1 or blocks <= layout.first_data:
            raise DiskError("invalid disk image geometry")
        fs = cls.__new__(cls)
        fs.layout = layout
        fs.disk = disk
        fs.check()
        return fs


FS_COMMANDS = {"mkdir", "ls", "write", "cat", "rm", "stat", "fsstat", "check"}


def execute(fs, args):
    match args:
        case ["mkdir", path]:
            fs.mkdir(path)
        case ["ls", path]:
            return "\n".join(fs.ls(path))
        case ["write", path, *words] if words:
            fs.write(path, " ".join(words).encode("utf-8"))
        case ["cat", path]:
            return fs.cat(path).decode("utf-8", errors="replace").removesuffix("\n")
        case ["rm", path]:
            fs.rm(path)
        case ["stat", path]:
            return fs.stat(path)
        case ["fsstat"]:
            return fs.fsstat()
        case ["check"]:
            return fs.check()
        case _:
            raise DiskError("commands: mkdir PATH, ls PATH, write PATH TEXT, cat PATH, rm PATH, stat PATH, fsstat, check")
    return ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=Path("hw6.img"))
    parser.add_argument("--blocks", type=int, default=256)
    parser.add_argument("--inodes", type=int, default=128)
    args = parser.parse_args()
    try:
        fs = ToyFS.load(args.image) if args.image.exists() else ToyFS(args.blocks, args.inodes)
    except (OSError, DiskError) as error:
        parser.error(str(error))
    while True:
        try:
            command = shlex.split(input())
            match command:
                case ["exit"]:
                    return
                case ["save"]:
                    fs.save(args.image)
                case ["load"]:
                    fs = ToyFS.load(args.image)
                case []:
                    continue
                case _:
                    output = execute(fs, command)
                    if output:
                        print(output)
        except EOFError:
            return
        except (OSError, ValueError) as error:
            print(f"Error: {error}")


if __name__ == "__main__":
    main()
