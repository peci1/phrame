__author__ = 'Martin Pecka'

import codecs


class Codec(codecs.Codec):

    def encode(self, input, errors='strict'):
        return codecs.charmap_encode(input, errors, encoding_table)

    def decode(self, input, errors='strict'):
        return codecs.charmap_decode(input, errors, decoding_table)


class IncrementalEncoder(codecs.IncrementalEncoder):
    def encode(self, input, final=False):
        return codecs.charmap_encode(input, self.errors, encoding_table)[0]


class IncrementalDecoder(codecs.IncrementalDecoder):
    def decode(self, input, final=False):
        return codecs.charmap_decode(input, self.errors, decoding_table)[0]


class StreamWriter(Codec, codecs.StreamWriter):
    pass


class StreamReader(Codec, codecs.StreamReader):
    pass


def getregentry():
    return codecs.CodecInfo(
        name='lat2-console',
        encode=Codec().encode,
        decode=Codec().decode,
        incrementalencoder=IncrementalEncoder,
        incrementaldecoder=IncrementalDecoder,
        streamreader=StreamReader,
        streamwriter=StreamWriter,
    )


decoding_table = (
    '©'     #  0x00
    '®'     #  0x01
    '─'     #  0x02
    '┴'     #  0x03
    '♦'     #  0x04
    '┬'     #  0x05
    '╚'     #  0x06
    '╠'     #  0x07
    '═'     #  0x08
    '└'       #  0x09
    '┌'       #  0x0A
    '┼'     #  0x0B
    '─'     #  0x0C
    'Ĺ'       #  0x0D
    'ĺ'     #  0x0E
    '⊏'     #  0x0F
    'ő'     #  0x10
    'ˉ'     #  0x11
    '╦'     #  0x12
    'Ť'     #  0x13
    '≥'     #  0x14
    '≠'     #  0x15
    '╩'     #  0x16
    '˝'     #  0x17
    '↑'     #  0x18
    '↓'     #  0x19
    '→'     #  0x1A
    '←'     #  0x1B
    '␍'     #  0x1C
    '®'     #  0x1D
    'Œ'     #  0x1E
    'œ'     #  0x1F
    ' '        #  0x20
    '!'        #  0x21
    '"'        #  0x22
    '#'        #  0x23
    '$'        #  0x24
    '%'        #  0x25
    '&'        #  0x26
    "'"        #  0x27
    '('        #  0x28
    ')'        #  0x29
    '*'        #  0x2A
    '+'        #  0x2B
    ','        #  0x2C
    '-'        #  0x2D
    '.'        #  0x2E
    '/'        #  0x2F
    '0'        #  0x30
    '1'        #  0x31
    '2'        #  0x32
    '3'        #  0x33
    '4'        #  0x34
    '5'        #  0x35
    '6'        #  0x36
    '7'        #  0x37
    '8'        #  0x38
    '9'        #  0x39
    ':'        #  0x3A
    ';'        #  0x3B
    '<'        #  0x3C
    '='        #  0x3D
    '>'        #  0x3E
    '?'        #  0x3F
    '@'        #  0x40
    'A'        #  0x41
    'B'        #  0x42
    'C'        #  0x43
    'D'        #  0x44
    'E'        #  0x45
    'F'        #  0x46
    'G'        #  0x47
    'H'        #  0x48
    'I'        #  0x49
    'J'        #  0x4A
    'K'        #  0x4B
    'L'        #  0x4C
    'M'        #  0x4D
    'N'        #  0x4E
    'O'        #  0x4F
    'P'        #  0x50
    'Q'        #  0x51
    'R'        #  0x52
    'S'        #  0x53
    'T'        #  0x54
    'U'        #  0x55
    'V'        #  0x56
    'W'        #  0x57
    'X'        #  0x58
    'Y'        #  0x59
    'Z'        #  0x5A
    '['        #  0x5B
    '\\'       #  0x5C
    ']'        #  0x5D
    '^'        #  0x5E
    '_'        #  0x5F
    '`'        #  0x60
    'a'        #  0x61
    'b'        #  0x62
    'c'        #  0x63
    'd'        #  0x64
    'e'        #  0x65
    'f'        #  0x66
    'g'        #  0x67
    'h'        #  0x68
    'i'        #  0x69
    'j'        #  0x6A
    'k'        #  0x6B
    'l'        #  0x6C
    'm'        #  0x6D
    'n'        #  0x6E
    'o'        #  0x6F
    'p'        #  0x70
    'q'        #  0x71
    'r'        #  0x72
    's'        #  0x73
    't'        #  0x74
    'u'        #  0x75
    'v'        #  0x76
    'w'        #  0x77
    'x'        #  0x78
    'y'        #  0x79
    'z'        #  0x7A
    '{'        #  0x7B
    '|'        #  0x7C
    '}'        #  0x7D
    '~'        #  0x7E
    '¤'        #  0x7F
    '├'   #  0x80
    'ü'   #  0x81
    'é'   #  0x82
    'â'   #  0x83
    'ä'   #  0x84
    'à'   #  0x85
    '│'   #  0x86
    'ç'   #  0x87
    'ê'   #  0x88
    'ë'   #  0x89
    'è'   #  0x8A
    'ï'   #  0x8B
    'î'   #  0x8C
    '¨'   #  0x8D
    '╷'   #  0x8E
    '´'   #  0x8F
    '┘'   #  0x90
    '¸'   #  0x91
    '╵'   #  0x92
    'ô'   #  0x93
    'ö'   #  0x94
    '┤'   #  0x95
    '⨅'   #  0x96
    'ù'   #  0x97
    '╣'   #  0x98
    '╔'   #  0x99
    '╗'   #  0x9A
    'ý'   #  0x9B
    '£'   #  0x9C
    'ǎ'   #  0x9D
    'Ą'   #  0x9E
    'ą'   #  0x9F
    'á'     #  0xA0
    'í'     #  0xA1
    'ó'     #  0xA2
    'ú'     #  0xA3
    'ñ'     #  0xA4
    'Ñ'     #  0xA5
    'ć'     #  0xA6
    '╴'     #  0xA7
    '¿'     #  0xA8
    'č'     #  0xA9
    '¬'     #  0xAA
    'ď'     #  0xAB
    'Đ'     #  0xAC
    '¡'     #  0xAD
    '«'     #  0xAE
    '»'     #  0xAF
    '░'     #  0xB0
    '▒'     #  0xB1
    'đ'     #  0xB2
    'Ĺ'     #  0xB3
    'Í'     #  0xB4
    'ę'     #  0xB5
    '┐'     #  0xB6
    'ě'     #  0xB7
    '│'     #  0xB8
    'ĺ'     #  0xB9
    'Ł'     #  0xBA
    'ł'     #  0xBB
    '⨆'     #  0xBC
    'ń'     #  0xBD
    'ň'     #  0xBE
    'Ě'     #  0xBF
    'Ǎ'     #  0xC0
    'Ë'     #  0xC1
    'Î'     #  0xC2
    'Ç'     #  0xC3
    'Ę'     #  0xC4
    'Ď'     #  0xC5
    '║'     #  0xC6
    'ŕ'     #  0xC7
    '⊐'     #  0xC8
    'ř'     #  0xC9
    'Ś'     #  0xCA
    'ś'     #  0xCB
    'Ş'     #  0xCC
    'ş'     #  0xCD
    'ß'     #  0xCE
    'Š'     #  0xCF
    'š'     #  0xD0
    'ţ'     #  0xD1
    'ť'     #  0xD2
    '╝'     #  0xD3
    'ů'     #  0xD4
    'ű'     #  0xD5
    'Ź'     #  0xD6
    'ź'     #  0xD7
    '╪'     #  0xD8
    'É'     #  0xD9
    'Ć'     #  0xDA
    '█'     #  0xDB
    'Ż'     #  0xDC
    'ż'     #  0xDD
    'Ž'     #  0xDE
    'ž'     #  0xDF
    'ˇ'     #  0xE0
    '╬'     #  0xE1
    '⌄'     #  0xE2
    '╥'     #  0xE3
    '˙'     #  0xE4
    '˛'     #  0xE5
    'µ'     #  0xE6
    '━'     #  0xE7
    '‘'     #  0xE8
    '’'     #  0xE9
    '‚'     #  0xEA
    '“'     #  0xEB
    '”'     #  0xEC
    '„'     #  0xED
    '‹'     #  0xEE
    '›'     #  0xEF
    '€'     #  0xF0
    '±'     #  0xF1
    '≥'     #  0xF2
    '≤'     #  0xF3
    '≠'     #  0xF4
    'À'     #  0xF5
    '÷'     #  0xF6
    '≈'     #  0xF7
    '°'     #  0xF8
    'È'     #  0xF9
    '·'     #  0xFA
    'Ê'     #  0xFB
    'Ï'     #  0xFC
    'Ù'     #  0xFD
    '▄'     #  0xFE
    'Û'     #  0xFF
)

encoding_table = codecs.charmap_build(decoding_table)


def search_function(name):
    if name == 'lat2-console':
        return getregentry()
    return None
