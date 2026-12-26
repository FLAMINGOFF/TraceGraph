// Local helper for frontier.py. Accepts numeric CSR on stdin, returns raw UInt32 levels.
// The Metal shader is constant. No code or filenames are interpreted from stdin.
import Foundation
import Metal
import Darwin

private enum Failure: Error { case badInput, unavailable, dispatchFailed }

private let program = """
#include <metal_stdlib>
using namespace metal;
kernel void expandFrontier(
    device const uint *offsets [[buffer(0)]],
    device const uint *targets [[buffer(1)]],
    device atomic_uint *levels [[buffer(2)]],
    constant uint &count [[buffer(3)]],
    constant uint &depth [[buffer(4)]],
    uint i [[thread_position_in_grid]]) {
    if (i >= count || atomic_load_explicit(levels+i, memory_order_relaxed) != depth) {
        return;
    }
    for (uint j = offsets[i]; j < offsets[i+1]; ++j) {
        atomic_fetch_min_explicit(levels+targets[j], depth+1u, memory_order_relaxed);
    }
}
"""

private func readPacket() throws -> Data {
    let limit = 4 * (6 + 4_000_000 + 24_000_000)
    var packet = Data()
    while let bytes = try FileHandle.standardInput.read(upToCount: 65_536), !bytes.isEmpty {
        guard packet.count <= limit - bytes.count else { throw Failure.badInput }
        packet.append(bytes)
    }
    return packet
}

private func run() throws {
    let packet = try readPacket()
    guard packet.count >= 28, packet.count % 4 == 0,
          packet.prefix(4) == Data("TGF5".utf8) else { throw Failure.badInput }
    // Copy to aligned storage before reading little-endian words on Intel or Apple silicon.
    var words = [UInt32](repeating: 0, count: packet.count / 4)
    words.withUnsafeMutableBytes { destination in
        packet.copyBytes(to: destination)
        return ()
    }
    let nodes = Int(words[1])
    let edges = Int(words[2])
    let seed = Int(words[3])
    let hops = Int(words[4])
    let first = 5
    let neighbors = first + nodes + 1
    guard nodes > 0, nodes <= 4_000_000, edges <= 24_000_000,
          seed < nodes, hops <= 100, words.count == neighbors + edges,
          words[first] == 0, Int(words[neighbors - 1]) == edges else { throw Failure.badInput }
    for i in first..<(neighbors-1) {
        if words[i] > words[i+1] { throw Failure.badInput }
    }
    for j in neighbors..<words.count {
        if Int(words[j]) >= nodes { throw Failure.badInput }
    }
    guard let device = MTLCreateSystemDefaultDevice(),
          let queue = device.makeCommandQueue() else { throw Failure.unavailable }
    let library = try device.makeLibrary(source: program, options: nil)
    guard let function = library.makeFunction(name: "expandFrontier") else { throw Failure.unavailable }
    let pipeline = try device.makeComputePipelineState(function: function)
    let mode: MTLResourceOptions = .storageModeShared
    let ranges = words.withUnsafeBytes { source -> MTLBuffer? in
        guard let base = source.baseAddress else { return nil }
        return device.makeBuffer(bytes: base.advanced(by: 4 * first),
                                 length: 4 * (nodes + 1), options: mode)
    }
    let entries = words.withUnsafeBytes { source -> MTLBuffer? in
        if edges == 0 { return device.makeBuffer(length: 4, options: mode) }
        guard let base = source.baseAddress else { return nil }
        return device.makeBuffer(bytes: base.advanced(by: 4 * neighbors),
                                 length: 4 * edges, options: mode)
    }
    guard let offsets = ranges, let targets = entries,
          let levels = device.makeBuffer(length: 4 * nodes, options: mode)
    else { throw Failure.unavailable }
    let output = levels.contents().bindMemory(to: UInt32.self, capacity: nodes)
    output.initialize(repeating: UInt32.max, count: nodes)
    output[seed] = 0

    let width = min(256, pipeline.maxTotalThreadsPerThreadgroup)
    let grid = MTLSize(width: (nodes + width - 1) / width, height: 1, depth: 1)
    let group = MTLSize(width: width, height: 1, depth: 1)
    for depth in 0..<hops {
        guard let command = queue.makeCommandBuffer(),
              let encoder = command.makeComputeCommandEncoder() else { throw Failure.dispatchFailed }
        var size = UInt32(nodes)
        var current = UInt32(depth)
        encoder.setComputePipelineState(pipeline)
        encoder.setBuffer(offsets, offset: 0, index: 0)
        encoder.setBuffer(targets, offset: 0, index: 1)
        encoder.setBuffer(levels, offset: 0, index: 2)
        encoder.setBytes(&size, length: 4, index: 3)
        encoder.setBytes(&current, length: 4, index: 4)
        encoder.dispatchThreadgroups(grid, threadsPerThreadgroup: group)
        encoder.endEncoding()
        command.commit()
        command.waitUntilCompleted()
        guard command.status == .completed else { throw Failure.dispatchFailed }
    }
    let result = Data(bytes: levels.contents(), count: 4 * nodes)
    try FileHandle.standardOutput.write(contentsOf: result)
}

do {
    try run()
} catch {
    FileHandle.standardError.write(Data("FRONTIER_FAILED\n".utf8))
    exit(2)
}
