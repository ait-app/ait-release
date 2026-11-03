"""Validate committed iOS metadata before creating a desktop release tag."""

import hashlib
import json
from pathlib import Path
import plistlib
import re
import subprocess

import yaml

IOS = Path("apps/mobile/ios")
PODSPEC = "packages/expo-two-way-audio/ios/ExpoTwoWayAudio.podspec"
POD = "ExpoTwoWayAudio"
FILES = ("apps/mobile/native-release-version.js", str(IOS / "Ait/Info.plist"),
         str(IOS / "Podfile"), str(IOS / "Podfile.lock"), str(IOS / "Gemfile"),
         str(IOS / "Gemfile.lock"), PODSPEC)


def run(arguments, directory):
    try:
        result = subprocess.run(arguments, cwd=directory, text=True, capture_output=True)
    except OSError as error:
        raise ValueError(f"iOS 发布校验无法运行 {arguments[0]}：{error}") from None
    if result.returncode:
        raise ValueError(f"iOS 发布校验失败：{result.stderr.strip()}")
    return result.stdout


def podspec_metadata(directory, cocoapods):
    # CocoaPods stores local podspecs as JSON in its sandbox. Match that checksum,
    # rather than the Ruby podspec file's hash, using the locked CocoaPods version.
    script = """
gem 'cocoapods', ARGV.fetch(0)
require 'cocoapods'
require 'digest'
require 'json'
spec = Pod::Specification.from_file(ARGV.fetch(1))
puts JSON.generate(name: spec.name, version: spec.version.to_s,
                   checksum: Digest::SHA1.hexdigest(spec.to_pretty_json))
"""
    try:
        return json.loads(run(["ruby", "-e", script, cocoapods, PODSPEC], directory))
    except ValueError as error:
        raise ValueError(f"无法校验本地 Pod checksum；需要 Ruby 和锁定的 CocoaPods {cocoapods}，"
                         f"请在 ait 的 apps/mobile/ios 执行 bundle install。{error}") from None


def verify(directory):
    directory = Path(directory)
    expected = json.loads(run(["node", "-e", """
const { getNativeReleaseVersion } = require('./apps/mobile/native-release-version.js');
console.log(JSON.stringify(getNativeReleaseVersion(require('./apps/mobile/package.json').version)));
"""], directory))
    try:
        info = plistlib.loads((directory / IOS / "Ait/Info.plist").read_bytes())
        lock = yaml.safe_load((directory / IOS / "Podfile.lock").read_text())
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ValueError(f"iOS 原生元数据无法读取：{error}") from None
    for key, label, required in (
        ("CFBundleShortVersionString", "iOS 版本", expected["appVersion"]),
        ("CFBundleVersion", "iOS CFBundleVersion", expected["iosBuildNumber"]),
    ):
        if info.get(key) != required:
            raise ValueError(f"{label} {info.get(key)} 与源码预期 {required} 不一致；"
                             "请使用生产身份运行 Expo prebuild 并提交 iOS 原生元数据后再发布。")
    if not isinstance(lock, dict) or not isinstance(lock.get("PODS"), list):
        raise ValueError("iOS Podfile.lock 缺少有效的 PODS 列表。")
    package = json.loads((directory / "packages/expo-two-way-audio/package.json").read_text())
    versions = []
    for entry in lock["PODS"]:
        for name in entry if isinstance(entry, dict) else [entry]:
            match = re.fullmatch(r"ExpoTwoWayAudio \(([^)]+)\)", str(name))
            if match:
                versions.append(match[1])
    if versions != [package["version"]]:
        raise ValueError(f"Podfile.lock 的 {POD} 版本 {versions} 与 package 版本 {package['version']} 不一致；"
                         "请使用锁定的 CocoaPods 更新并提交 Podfile.lock。")
    sources = lock.get("EXTERNAL SOURCES", {}).get(POD, {})
    if sources.get(":path") != "../../../packages/expo-two-way-audio/ios":
        raise ValueError(f"Podfile.lock 的 {POD} 必须来自仓库内的本地 podspec。")
    checksum = hashlib.sha1((directory / IOS / "Podfile").read_bytes()).hexdigest()
    if lock.get("PODFILE CHECKSUM") != checksum:
        raise ValueError("Podfile.lock 的 PODFILE CHECKSUM 与提交的 Podfile 不一致。")
    cocoapods = lock.get("COCOAPODS")
    gemfile = (directory / IOS / "Gemfile").read_text()
    bundle = (directory / IOS / "Gemfile.lock").read_text()
    pinned = re.search(r'gem [\'"]cocoapods[\'"]\s*,\s*[\'"]= ([\d.]+)[\'"]', gemfile)
    bundled = re.search(r"^    cocoapods \(([\d.]+)\)$", bundle, re.MULTILINE)
    if not pinned or not bundled or pinned[1] != bundled[1] or pinned[1] != cocoapods:
        raise ValueError("Gemfile、Gemfile.lock 与 Podfile.lock 的 CocoaPods 版本不一致。")
    spec = podspec_metadata(directory, cocoapods)
    if spec.get("name") != POD or spec.get("version") != package["version"]:
        raise ValueError(f"{POD} podspec 版本与 package 版本不一致。")
    if lock.get("SPEC CHECKSUMS", {}).get(POD) != spec["checksum"]:
        raise ValueError(f"Podfile.lock 的 {POD} checksum 与当前 podspec 不一致；"
                         "请运行 bundle exec pod install，再用 --deployment 验证并提交锁文件。")
    print(f"iOS {expected['appVersion']} / {expected['iosBuildNumber']}：原生版本与本地 Pod 锁文件一致。", flush=True)
