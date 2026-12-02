import Foundation
import Security

// Read the PKCS#12 password from the pipe. Import only into the supplied temporary keychain.
func require(_ result: OSStatus) {
    if result != errSecSuccess {
        FileHandle.standardError.write(Data("导入身份失败（OSStatus \(result)）\n".utf8))
        exit(1)
    }
}
guard CommandLine.arguments.count == 3 else { exit(2) }
var keychain: SecKeychain?
require(SecKeychainOpen(CommandLine.arguments[1], &keychain))
guard let keychain else { exit(1) }
let data = try Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[2]))
let pass = String(decoding: FileHandle.standardInput.readDataToEndOfFile(), as: UTF8.self)
var signer: SecTrustedApplication?
require(SecTrustedApplicationCreateFromPath("/usr/bin/codesign", &signer))
guard let signer else { exit(1) }
var access: SecAccess?
require(SecAccessCreate("BodyCoach temporary signing key" as CFString, [signer] as CFArray, &access))
guard let access else { exit(1) }
let options: [CFString: Any] = [kSecImportExportKeychain: keychain, kSecImportExportPassphrase: pass,
                                kSecImportExportAccess: access]
var result: CFArray?
require(SecPKCS12Import(data as CFData, options as CFDictionary, &result))
