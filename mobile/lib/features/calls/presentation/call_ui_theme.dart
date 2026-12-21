import 'package:flutter/material.dart';

/// Shared dark palette for the mobile calling surfaces (dial pad + in-call).
class CallUiColors {
  const CallUiColors._();

  static const Color backgroundTop = Color(0xFF080D18);
  static const Color backgroundMid = Color(0xFF0D1526);
  static const Color backgroundBottom = Color(0xFF080D18);

  static const Color surface = Color(0xFF121B2E);
  static const Color surfaceElevated = Color(0xFF17233A);
  static const Color surfaceBorder = Color(0xFF26344F);

  static const Color keypadSurface = Color(0xFF131D31);
  static const Color keypadBorder = Color(0xFF24324B);

  static const Color textPrimary = Color(0xFFF8FAFC);
  static const Color textSecondary = Color(0xFF94A3B8);
  static const Color textMuted = Color(0xFF64748B);

  static const Color accent = Color(0xFF10B981);
  static const Color accentBright = Color(0xFF34D399);
  static const Color danger = Color(0xFFEF4444);
  static const Color dangerBright = Color(0xFFF87171);
  static const Color speaking = Color(0xFF2DD4BF);
  static const Color pillSurface = Color(0xFF101A2C);

  static const LinearGradient pageGradient = LinearGradient(
    begin: Alignment.topCenter,
    end: Alignment.bottomCenter,
    colors: [backgroundTop, backgroundMid, backgroundBottom],
  );
}

String formatCallDuration(Duration duration) {
  final totalSeconds = duration.isNegative ? 0 : duration.inSeconds;
  final hours = totalSeconds ~/ 3600;
  final minutes = (totalSeconds % 3600) ~/ 60;
  final seconds = totalSeconds % 60;
  String two(int value) => value.toString().padLeft(2, '0');
  if (hours > 0) {
    return '${two(hours)}:${two(minutes)}:${two(seconds)}';
  }
  return '${two(minutes)}:${two(seconds)}';
}

String callInitials(String? name, String phone) {
  final cleanName = name?.trim() ?? '';
  final source = cleanName.isNotEmpty ? cleanName : phone.trim();
  if (source.isEmpty) return '?';

  final words = source
      .split(RegExp(r'\s+'))
      .where((word) => word.isNotEmpty)
      .toList();
  if (words.length >= 2) {
    return '${words.first[0]}${words[1][0]}'.toUpperCase();
  }

  final alphanumeric = source.replaceAll(RegExp(r'[^A-Za-z0-9]'), '');
  if (alphanumeric.isEmpty) return '#';
  final end = alphanumeric.length >= 2 ? 2 : 1;
  return alphanumeric.substring(0, end).toUpperCase();
}
