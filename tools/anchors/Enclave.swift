import CryptoKit
import Darwin
import Foundation
import LocalAuthentication
import Security

enum AnchorError: Error { case unavailable, refused }

func fingerprint(_ bytes: Data) -> String {
    SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
}

@available(macOS 11.0, *)
func run(_ a: [String]) throws {
    typealias Key = SecureEnclave.P256.Signing.PrivateKey
    guard SecureEnclave.isAvailable else { throw AnchorError.unavailable }
    _ = umask(0o077)
    if a.count == 4 && a[1] == "create" {
        guard let access = SecAccessControlCreateWithFlags(
            nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly, [.privateKeyUsage], nil
        ) else { throw AnchorError.refused }
        let key = try Key(compactRepresentable: false, accessControl: access, authenticationContext: nil)
        let spki = key.publicKey.derRepresentation
        try key.dataRepresentation.write(to: URL(fileURLWithPath: a[2]), options: .withoutOverwriting)
        try spki.write(to: URL(fileURLWithPath: a[3]), options: .withoutOverwriting)
        print(fingerprint(spki))
        return
    }
    guard a.count == 5 && a[1] == "sign", a[4].utf8.count == 64,
          a[4].utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) })
    else { throw AnchorError.refused }
    let key = try Key(dataRepresentation: Data(contentsOf: URL(fileURLWithPath: a[2])), authenticationContext: nil)
    guard fingerprint(key.publicKey.derRepresentation) == a[3] else { throw AnchorError.refused }
    let data = Data("TraceGraph custody receipt v1\n\(a[4])\n".utf8)
    let signature = try key.signature(for: data)
    guard key.publicKey.isValidSignature(signature, for: data) else { throw AnchorError.refused }
    try signature.derRepresentation.write(to: URL(fileURLWithPath: "signature.bin"),
                                          options: .withoutOverwriting)
}

do {
    guard #available(macOS 11.0, *) else { throw AnchorError.unavailable }
    try run(CommandLine.arguments)
} catch {
    FileHandle.standardError.write(Data("Secure Enclave operation failed.\n".utf8))
    exit(1)
}
