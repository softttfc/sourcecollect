_K = (171, 205, 93, 137, 42, 199, 76, 158)

def _X(h):
    n = len(_K)
    out = []
    i = 0
    while i < len(h):
        out.append(chr(int(h[i:i + 4], 16) ^ _K[i // 4 % n]))
        i += 4
    return ''.join(out)
import base64
import json
import random
import re
import struct
import time
import uuid
try:
    import requests
except Exception:
    requests = None
try:
    from Crypto.Cipher import AES, PKCS1_v1_5
    from Crypto.PublicKey import RSA
    from Crypto.Util.Padding import pad, unpad
except Exception:
    AES = PKCS1_v1_5 = RSA = None
try:
    from base.spider import Spider as BaseSpider
except Exception:

    class BaseSpider(object):
        pass

class Spider(BaseSpider):
    CONFIG = {_X('00ca00bd002d00c7004b00aa0029'): _X('6c188c97'), _X('00db00b8003f00e5004300a4000700fb00d2'): _X('00e60084001a00ef00670086007c00d900e8009e002c00ce0079008e002e00ad00ef009c001800cb006b0096001900df00ea00f9001a00c7006b0083000f00dc00c2009c001600cb004d0096000f00ec0093009e002700d3004200ad001500e7008000bf002e00f0004b00f6000700ae009200b9006500ed0018008c007900ae00db009a001b00e6006800ac002b00cb00da0080002d00c2006500ae001b00b500980084001800df006100a3007800fb00ff00a9002b00ee00130095001f00d100c1009c006500bb004100be003c00d2009d009f006400cb004400b4002100ec00f800fc000b00b1005900f3001c00c800ef00ba003700d800480092003800c700c30099000d00d9006900fe000400e4009a00fb002c00d0001d00b5003c00da009d00a0006d00ed001800b1003e00ae009200e2000800f9007d0096007900eb00e400b4006400d9007800f7001d00ca00d900be003400e6005c00a2001600b500ef0084003800b0004000a4007f00dd008000b7001f00ca005f00e8002700c400f80094007200db001200b4003800e900e100a2003400e0005e00ac002500ad00cc00ba001400cd006b0096000d00dc'), _X('00c6009e003c00ef004f0084002300fa00ce'): _X('00fd00fd006900d1007b009d000200c700f9009a001300bf007e00f7000600d100ef0097001b00c0006b0080007900dd00ff0097001f00ba007a0093007c00a3'), _X('00cf00ac002900e8006300b1'): _X('00e4008e006c00c8001a00f1000900af009200fa001800cf001b00f7000f00d80098008b006b00b9001f00ff000f00df009c008c006500b900190085007900db'), _X('00db00a6003a'): _X('00c800a2003000a7004e00ad002000e600d300a1007300f1004900be002800e400c000a7'), _X('00c300a2002e00fd'): _X('00c300b9002900f9005900fd006300b100ca00b7006c00a4001b00f3007900a8009d00f4006f00bc001a00f7006200fd00c400be007300e8005a00ea002b00eb00ca00a3003a00f3004200a8003900b000c600b4002c00ea004600a8003900fa008500ae003200e4000500a6003600af008500b9002500fd'), _X('00dd0083003c00e4004f'): _X('009c00e3006d00a7001a00e9007e'), _X('00cd00bf003200e4'): _X('84765184006900e20006841a5105')}

    def getName(self):
        return self.cfg.get(_X('00ca00bd002d00c7004b00aa0029'), _X('6c188c97'))

    def init(self, extend=_X('')):
        self.cfg = dict(self.CONFIG)
        if isinstance(extend, str) and _X('008f') in extend:
            path, key = extend.split(_X('008f'), 1)
            ext = self._load_config(path.strip(), key.strip())
            if isinstance(ext, dict):
                self.cfg.update(ext)
            elif ext:
                self.cfg[_X('00c300a2002e00fd')] = str(ext).strip()
        elif isinstance(extend, dict):
            self.cfg.update(extend)
        elif isinstance(extend, str) and extend.strip():
            try:
                self.cfg.update(json.loads(extend)) if extend.startswith(_X('00d0')) else setattr(self, _X('00c300a2002e00fd'), extend.strip())
            except:
                self.cfg[_X('00c300a2002e00fd')] = extend.strip()
        self.host = str(self.cfg.get(_X('00c300a2002e00fd'), _X(''))).rstrip(_X('0084'))
        self.public_key = str(self.cfg.get(_X('00db00b8003f00e5004300a4000700fb00d2'), _X('')))
        self.data_key = str(self.cfg.get(_X('00c6009e003c00ef004f0084002300fa00ce'), _X('')))
        self.data_iv = str(self.cfg.get(_X('00cf00ac002900e8006300b1'), _X('')))
        self.common_key = _X('00ce00a9006800ef004e00b4002b00eb00c800b5002800e4004f00a0003d00ff')
        self.version = str(self.cfg.get(_X('00dd0083003c00e4004f'), _X('009800e3006d00a7001800e9007d')))
        self.session = requests.Session() if requests else None
        self.dynamic_key = _X('')
        from_config = self.cfg.get(_X('00cd00bf003200e4'), _X(''))
        self.line_order, self.line_block = ([], [])
        if from_config and _X('00eb') in from_config:
            parts = from_config.split(_X('00eb'))
            if parts[0].strip():
                self.line_order = [k.strip() for k in re.split(_X('008700b1001d00c9'), parts[0]) if k.strip()]
            if len(parts) > 1 and parts[1].strip():
                self.line_block = [k.strip() for k in re.split(_X('008700b1001d00c9'), parts[1]) if k.strip()]
        elif from_config:
            self.line_order = [k.strip() for k in re.split(_X('008700b1001d00c9'), from_config) if k.strip()]
        if self.host and self.session and self.host.endswith((_X('008500b9002500fd'), _X('008500a7002e00e60044'))):
            try:
                domain = self.session.get(self.host, timeout=12).json().get(_X('00cf00a2003000e8004300a9'), _X('')).strip().rstrip(_X('0084'))
                if domain:
                    self.host = domain
            except:
                pass
        if self.host:
            try:
                self._load_dynamic_key()
            except:
                pass

    def _load_config(self, config_path, config_key=None):
        try:
            fetcher = self.fetch if hasattr(self, _X('00cd00a8002900ea0042')) else lambda url, **kw: requests.get(url, timeout=12)
            content = fetcher(config_path, headers={}).text
            try:
                config = json.loads(content)
            except:
                content = re.sub(_X('008300a8002500f9004500b5003800c200d800e6003900ec004c00a6003900f200df0091002e00a2005600aa002300fa00de00a1003800d5000400a2003400ee00c400bf002900fa007600b4006600a3008200b1007200a6000400ed007300ba00d700e2000100a3000400ed007300c2008100e2'), _X(''), content, flags=re.MULTILINE | re.DOTALL)
                config = json.loads(re.search(_X('00830091002600d2007600b4001000cd00f600e7000100f40003'), content).group(1))
            return config.get(config_key) if config_key else config
        except:
            return None

    def isVideoFormat(self, url):
        return bool(re.search(_X('008300f2003400a0007600e9006400a1009100a0002d00bd005600aa007f00eb009300b1003b00e5005c00bb002100f500dd00b1003c00ff004300bb003800ed00d700a0003200ff005600aa003c00fa00d700a0006900e8005600b0002100e8008200e5006200b3007600f8006200b4008200f20079'), str(url)))

    def manualVideoCheck(self):
        return False

    @staticmethod
    def _varint(value):
        value = int(value)
        out = bytearray()
        while value > 127:
            out.append(value & 127 | 128)
            value >>= 7
        out.append(value)
        return bytes(out)

    @classmethod
    def _pb_int(cls, field, value):
        return cls._varint(field << 3) + cls._varint(value)

    @classmethod
    def _pb_bytes(cls, field, value):
        if isinstance(value, str):
            value = value.encode(_X('00de00b9003b00a40012'))
        return cls._varint(field << 3 | 2) + cls._varint(len(value)) + value

    @staticmethod
    def _read_varint(data, pos):
        value = 0
        shift = 0
        while pos < len(data):
            b = data[pos]
            pos += 1
            value |= (b & 127) << shift
            if not b & 128:
                return (value, pos)
            shift += 7
        raise ValueError(_X('00c900ac003900a9005a00b5002300ea00c400af002800ef000a00b1002d00ec00c200a30029'))

    @classmethod
    def _pb_parse(cls, data):
        fields = {}
        pos = 0
        while pos < len(data):
            key, pos = cls._read_varint(data, pos)
            field, wire = (key >> 3, key & 7)
            if wire == 0:
                value, pos = cls._read_varint(data, pos)
            elif wire == 1:
                value = data[pos:pos + 8]
                pos += 8
            elif wire == 2:
                size, pos = cls._read_varint(data, pos)
                value = data[pos:pos + size]
                pos += size
            elif wire == 5:
                value = data[pos:pos + 4]
                pos += 4
            else:
                raise ValueError(_X('00de00a3002e00fc005a00b7002300ec00df00a8003900a9005a00b5002300ea00c400af002800ef000a00b0002500ec00ce00ed002900f0005a00a2007600be008e00be') % wire)
            fields.setdefault(field, []).append(value)
        return fields

    @staticmethod
    def _first(fields, number, default=b''):
        values = fields.get(number)
        return values[0] if values else default

    @staticmethod
    def _text(value):
        if isinstance(value, bytes):
            return value.decode(_X('00de00b9003b00a40012'), _X('00c200aa003300e6005800a2'))
        return str(value or _X(''))

    @staticmethod
    def _random(length):
        chars = _X('009a00ff006e00bd001f00f1007b00a6009200fd001c00cb00690083000900d800ec0085001400c30061008b000100d000e4009d000c00db00790093001900c800fc0095000400d3004b00a5002f00fa00ce00ab003a00e1004300ad002700f200c600a3003200f9005b00b5003f00ea00de00bb002a00f1005300bd')
        return _X('').join((random.choice(chars) for _ in range(max(0, length - 1)))) + _X('0096')

    @staticmethod
    def _check_crypto():
        if AES is None or RSA is None:
            raise RuntimeError(_X('7f915cdc007d00f9005300a4003e00e700db00b9003200ed004500aa0029'))

    @classmethod
    def _aes_encrypt_ecb(cls, text, key):
        cls._check_crypto()
        cipher = AES.new(key.encode(_X('00de00b9003b00a40012')), AES.MODE_ECB)
        return base64.b64encode(cipher.encrypt(pad(text.encode(_X('00de00b9003b00a40012')), AES.block_size))).decode(_X('00de00b9003b00a40012'))

    @classmethod
    def _aes_decrypt_ecb(cls, text, key):
        cls._check_crypto()
        raw = base64.b64decode(text)
        cipher = AES.new(key.encode(_X('00de00b9003b00a40012')), AES.MODE_ECB)
        return unpad(cipher.decrypt(raw), AES.block_size).decode(_X('00de00b9003b00a40012'), _X('00c200aa003300e6005800a2'))

    @classmethod
    def _aes_encrypt_cbc_hex(cls, text, key):
        cls._check_crypto()
        key_b = key.encode(_X('00de00b9003b00a40012'))
        cipher = AES.new(key_b, AES.MODE_CBC, iv=key_b)
        return cipher.encrypt(pad(text.encode(_X('00de00b9003b00a40012')), AES.block_size)).hex()

    @classmethod
    def _rsa_encrypt(cls, text, public_key_b64):
        cls._check_crypto()
        der = base64.b64decode(public_key_b64)
        key = RSA.import_key(der)
        return base64.b64encode(PKCS1_v1_5.new(key).encrypt(text.encode(_X('00de00b9003b00a40012')))).decode(_X('00de00b9003b00a40012'))

    def _device(self):
        uid = uuid.uuid4().hex.upper()
        return {_X('00c800a2002800e7005e00b50035'): _X('00e80083'), _X('00dd0083003c00e4004f'): self.version, _X('00c800bd002800c0004e'): _X('00e60099006b00b1001300f4001600bb0099008b001e00d3006b'), _X('00d200a2002800e7004d'): 0, _X('00cd00ac003e00fd005f00b5002900ec'): _X('00f300a4003c00e6004700ae'), _X('00db00a6003a'): self.cfg.get(_X('00db00a6003a'), _X('')), _X('00de00b8003400ed'): uid, _X('00d900a8002e00e6004600b2003800f700c400a3'): _X('009a00fd006500b9005200f5007e00a90099'), _X('00c600ac003e'): _X('009b00ff007800ba006b00f7007c00bb0098008c006d00b9000f00f4000d00ae009b00e8006e00c8001a00f7006900ad00ea00fd006d'), _X('00ca00af003400ed'): _X('009800f4006a'), _X('00c600a2003900ec0046'): _X('00e600ff006d00b80018008c007d00af00ea008e'), _X('00db00a1003c00fd'): _X('00ca00a3003900fb004500ae0028'), _X('00de00a9003400ed'): uid, _X('00cf00bd0034'): _X('009f00f9006d'), _X('00c500a80029'): _X('009a'), _X('00c700ac003300ee'): _X('00d100a5'), _X('00c900bf003c00e7004e'): _X('00f300a4003c00e6004700ae'), _X('00cf00a8003300fa004300b30035'): _X('009900e3006a00bc'), _X('00ca00bd002d00c7004b00aa0029'): self.cfg.get(_X('00ca00bd002d00c7004b00aa0029'), _X('6af36c8c')), _X('00c800bd0028'): _X('00ca00bf003000bf001e00ea003a00a600ca'), _X('00c800a5003400ed'): _X('009a00fd006d00b9001a'), _X('00c800ac002f00fb004300a2003e'): _X('008e0088006500ac001200f6006900a7009f00e8001800b0000f00ff007c00bb0092008c'), _X('00f400bb001200fa006900a8002800fb'): 30, _X('00dd0082002e'): _X('009a00fc'), _X('00dd'): 1, _X('00df00a8003300e8004400b3000500fa'): _X(''), _X('00dd008c002d00f9'): self.version.replace(_X('0085'), _X('')), _X('00cf00a8002b00e0004900a2'): 0, _X('00ca00a3003900fb004500ae002800d700ef'): uid.lower()[:16]}

    def _public_headers(self, protobuf=True):
        key = self.dynamic_key or self.public_key
        device = self._device()
        timestamp = int(time.time() * 1000)
        random_str = self._random(16)
        vapp = device.get(_X('00dd008c002d00f9')) or _X('009800fd006c00b0')
        device[_X('00d800a4003a')] = self._rsa_encrypt(str(timestamp) + random_str + vapp, key)
        device[_X('00d900ac003300ed004500aa001300ed00df00bf')] = random_str
        device[_X('00df00a4003000ec005900b3002d00f300db')] = timestamp
        sig23 = self._aes_encrypt_ecb(str(timestamp) + random_str, self.data_iv)
        device[_X('00d800a4003a00bb')] = sig23[:8]
        device[_X('00d800a4003a00ba')] = sig23[8:]
        params = self._aes_encrypt_cbc_hex(json.dumps(device, ensure_ascii=False, separators=(_X('0087'), _X('0091'))), self.common_key)
        ctype = _X('00ca00bd002d00e5004300a4002d00ea00c200a2003300a6005200ea003c00ec00c400b9003200eb005f00a1') if protobuf else _X('00ca00bd002d00e5004300a4002d00ea00c200a2003300a6004000b4002300f0009000ed003e00e1004b00b5003f00fb00df00f0002800fd004c00ea0074')
        accept = _X('00ca00bd002d00e5004300a4002d00ea00c200a2003300a6005200ea003c00ec00c400b9003200eb005f00a1') if protobuf else _X('00ca00bd002d00e5004300a4002d00ea00c200a2003300a6004000b4002300f0')
        return {_X('00fe00be003800fb00070086002b00fb00c500b9'): _X('00c400a6003500fd005e00b7006300ad008500fc006f00a7001b'), _X('00ea00ae003e00ec005a00b3'): accept, _X('00e800a2003300fd004f00a9003800b300ff00b4002d00ec'): ctype, _X('00db00b8003f00e5004300a4001c00ff00d900ac003000fa'): json.dumps({_X('00db00ac002f00e8004700b4000800ff00df00ac'): params}, ensure_ascii=False, separators=(_X('0087'), _X('0091')))}

    def _secure_body(self, params):
        timestamp = int(time.time() * 1000)
        random8 = self._random(8)
        fake20 = self._random(20)
        query = _X('008d').join((_X('008e00be006000ac0059') % (k, v) for k, v in params.items() if v is not None and str(v) != _X('')))
        encrypted = random8 + self._aes_encrypt_ecb(query + str(timestamp), self.data_key)
        return b''.join([self._pb_bytes(1, encrypted[:20]), self._pb_bytes(2, encrypted[20:]), self._pb_bytes(3, fake20), self._pb_int(4, timestamp), self._pb_bytes(5, random8)])

    def _post(self, path, body):
        if not self.session or not self.host:
            raise RuntimeError(_X('630e532e57825484839d5311597d8dbb'))
        r = self.session.post(self.host + path, data=body, headers=self._public_headers(True), timeout=18)
        r.raise_for_status()
        return r.content

    def _get_json(self, path):
        if not self.session or not self.host:
            raise RuntimeError(_X('630e532e57825484839d5311597d8dbb'))
        r = self.session.get(self.host + path, headers=self._public_headers(False), timeout=18)
        r.raise_for_status()
        return r.json()

    def _api_data(self, raw):
        return self._first(self._pb_parse(raw), 3, b'')

    def _load_dynamic_key(self):
        timestamp = int(time.time() * 1000)
        random_str = self._random(16)
        sign = self._rsa_encrypt(str(timestamp) + random_str, self.public_key)
        body = b''.join([self._pb_int(1, timestamp), self._pb_bytes(2, sign), self._pb_bytes(3, self._random(16)), self._pb_bytes(4, random_str), self._pb_bytes(5, self._random(16))])
        data = self._api_data(self._post(_X('008400ac002d00e0000500b1007900b100cd00a4003300ed000500a6003c00ee008400b7003200e7004f'), body))
        f = self._pb_parse(data)
        self.dynamic_key = _X('').join((self._text(self._first(f, n)) for n in (2, 3, 4, 5)))

    def _parse_cover(self, raw):
        f = self._pb_parse(raw)
        return {_X('00db00ac002900e1'): self._text(self._first(f, 1)), _X('00df00a5002800e40048'): self._text(self._first(f, 2))}

    def _parse_drama(self, raw):
        f = self._pb_parse(raw)
        cover = self._parse_cover(self._first(f, 2, b'')) if self._first(f, 2, b'') else {}
        return {_X('00dd00a2003900d6004300a3'): str(self._first(f, 3, 0)), _X('00dd00a2003900d6004400a6002100fb'): self._text(self._first(f, 5)), _X('00dd00a2003900d6005a00ae002f'): cover.get(_X('00df00a5002800e40048')) or cover.get(_X('00db00ac002900e1'), _X('')), _X('00dd00a2003900d6005800a2002100ff00d900a6002e'): self._text(self._first(f, 13)), _X('00dd00a2003900d6005300a2002d00ec'): str(self._first(f, 14, _X(''))), _X('00dd00a2003900d6004b00b5002900ff'): self._text(self._first(f, 1))}

    def _parse_drama_page(self, raw):
        page = self._pb_parse(self._api_data(raw))
        return [self._parse_drama(v) for v in page.get(1, [])]

    def _parse_video(self, raw):
        f = self._pb_parse(raw)
        return {_X('00df00a4002900e5004f'): self._text(self._first(f, 2)), _X('00db00ac002900e1'): self._text(self._first(f, 4)), _X('00d800a2002800fb004900a2'): self._text(self._first(f, 9)), _X('00d800a2002800fb004900a2001300fd00c5'): self._text(self._first(f, 10))}
    LINE_NAME_RENAME = {_X('84765184006900e2000200bd002500f400c200ac003300e4001900b2007400b7'): _X('76d65a1b9e7000bd0061'), _X('00d98410511400bd004100ef003e00ec00d800bd0074'): _X('76d65a1b9e7000bd0041')}

    def _rename_line(self, name):
        key = re.sub(_X('00f700be0076'), _X(''), str(name or _X(''))).lower()
        return self.LINE_NAME_RENAME.get(key, _X('76d65a1b9e7000bb0061'))

    def _rename_lines(self, lines):
        _X('90bb67ac65645484ff3151b14f157e218d44903053b676f45afc9eea007e00d5ffa775e55ed2537e531052c1ff404f438b6a6b02673c84545163903a53197272669579f7')
        counts = {}
        for line in lines:
            name = self._rename_line(line[_X('00c500ac003000ec')])
            counts[name] = counts.get(name, 0) + 1
            if name == _X('76d65a1b9e7000bb0061') and counts[name] > 1:
                name = _X('76d65a1b9e7000bb006100ea006900fa') % counts[name]
            line[_X('00c500ac003000ec')] = name
        return lines

    def _is_match_line(self, line_name, keyword):
        name = line_name.strip().lower()
        key = keyword.strip()
        try:
            if key.startswith(_X('0084')) and key.endswith(_X('0084')):
                return bool(re.search(key[1:-1], name, re.IGNORECASE))
        except:
            pass
        return key.lower() in name

    def _sort_and_filter_lines(self, lines):
        if not lines:
            return lines
        if self.line_block:
            filtered = [l for l in lines if not any((self._is_match_line(l[_X('00c500ac003000ec')], kw) for kw in self.line_block))]
            lines = filtered
        if self.line_order:
            sorted_lines = []
            remaining = lines[:]
            for keyword in self.line_order:
                matched, unmatched = ([], [])
                for line in remaining:
                    (matched if self._is_match_line(line[_X('00c500ac003000ec')], keyword) else unmatched).append(line)
                sorted_lines.extend(matched)
                remaining = unmatched
            lines = sorted_lines + remaining
        return lines

    def homeContent(self, filter):
        try:
            obj = self._get_json(_X('008400ac002d00e0000500b1007f00b100cf00bf003c00e4004b00e8002b00fb00df008e003c00fd004f00a0002300ec00d200f2003200fb004e00a2003e00dc00d200f0002900f0005a00a2001300f700cf'))
            classes = []
            for item in obj.get(_X('00cf00ac002900e8')) or []:
                if str(item.get(_X('00c500ac003000ec'), _X(''))) == _X('51c75487'):
                    continue
                tid, name = (str(item.get(_X('00c200a9'), _X(''))), str(item.get(_X('00c500ac003000ec'), _X(''))))
                if not tid:
                    continue
                classes.append({_X('00df00b4002d00ec007500ae0028'): tid, _X('00df00b4002d00ec007500a9002d00f300ce'): name})
            return {_X('00c800a1003c00fa0059'): classes}
        except:
            return {_X('00c800a1003c00fa0059'): []}

    def homeVideoContent(self):
        try:
            obj = self._get_json(_X('008400ac002d00e0000500a2003400b100dd00fe007200fa004f00a4003900ec00c200b9002400a6005e00a6002b00b100c700a4002e00fd'))
            data = obj.get(_X('00cf00ac002900e8'), _X(''))
            if data and isinstance(data, str):
                stripped = data.strip()
                if stripped and stripped[0] not in (_X('00f0'), _X('00d0')):
                    data = self._aes_decrypt_ecb(data, self.data_key)
                    data = self._aes_decrypt_ecb(data, self.data_iv)
            arr = json.loads(data) if isinstance(data, str) else data
            videos = []
            for block in arr or []:
                for section in block.get(_X('00d800a8003e00fd004300a8002200ed')) or []:
                    for vod in section.get(_X('00dd00a2003900c5004300b40038')) or []:
                        pic = (vod.get(_X('00c800a2002b00ec0058008e002100ff00cc00a8')) or {}).get(_X('00db00ac002900e1'), _X(''))
                        videos.append({_X('00dd00a2003900d6004300a3'): str(vod.get(_X('00c200a9'), _X(''))), _X('00dd00a2003900d6004400a6002100fb'): vod.get(_X('00c500ac003000ec'), _X('')), _X('00dd00a2003900d6005a00ae002f'): pic, _X('00dd00a2003900d6005800a2002100ff00d900a6002e'): vod.get(_X('00d900a8003000e8005800ac'), _X(''))})
            return {_X('00c700a4002e00fd'): videos}
        except:
            return {_X('00c700a4002e00fd'): []}

    def categoryContent(self, tid, pg, filter, extend):
        params = {_X('00db00ac003a00ec005900ae003600fb'): _X('009900fc'), _X('00df00b4002d00ec006300a3007d'): str(tid), _X('00db00ac003a00ec'): str(pg), _X('00dd00a2003900c6005800a3002900ec00e900b4'): _X('665f657d65ab957d'), _X('00dd00a2003900c8005800a2002d'): (extend or {}).get(_X('579b53f7'), _X('')), _X('00dd00a2003900c5004b00a9002b'): (extend or {}).get(_X('8b468acd'), _X('')), _X('00dd00a2003900ca004600a6003f00ed'): (extend or {}).get(_X('7cd05746'), _X('')), _X('00dd00a2003900d0004f00a6003e'): (extend or {}).get(_X('5edf4e30'), _X(''))}

        def _collect(raw):
            f = self._pb_parse(self._api_data(raw))
            out = []
            for item in f.get(1, []):
                if not isinstance(item, bytes):
                    continue
                df = self._pb_parse(item)
                pic = _X('')
                cover_raw = self._first(df, 2, b'')
                if cover_raw:
                    cf = self._pb_parse(cover_raw)
                    for vals in cf.values():
                        for v in vals:
                            t = self._text(v)
                            t = re.sub(_X('00f50096000300e1007700ed'), _X(''), t)
                            if t.startswith(_X('00c300b9002900f9')):
                                pic = t
                                break
                        if pic:
                            break
                out.append({_X('00dd00a2003900d6004300a3'): str(self._first(df, 3, 0)), _X('00dd00a2003900d6004400a6002100fb'): self._text(self._first(df, 5)), _X('00dd00a2003900d6005a00ae002f'): pic, _X('00dd00a2003900d6005800a2002100ff00d900a6002e'): self._text(self._first(df, 13))})
            return out
        try:
            dramas = _collect(self._post(_X('008400ac002d00e0000500b7003e00f100df00a2007200ff001f00e8002800ec00ca00a0003c00a6004900a6003800fb00cc00a2002f00f0'), self._secure_body(params)))
            if not dramas and params[_X('00dd00a2003900c6005800a3002900ec00e900b4')] != _X('67ab657d'):
                params[_X('00dd00a2003900c6005800a3002900ec00e900b4')] = _X('67ab657d')
                dramas = _collect(self._post(_X('008400ac002d00e0000500b7003e00f100df00a2007200ff001f00e8002800ec00ca00a0003c00a6004900a6003800fb00cc00a2002f00f0'), self._secure_body(params)))
            return {_X('00c700a4002e00fd'): dramas, _X('00db00ac003a00ec'): int(pg), _X('00db00ac003a00ec004900a8003900f000df'): 9999, _X('00c700a4003000e0005e'): 21, _X('00df00a2002900e80046'): 9999}
        except:
            return {_X('00c700a4002e00fd'): [], _X('00db00ac003a00ec'): int(pg or 1), _X('00db00ac003a00ec004900a8003900f000df'): 0, _X('00c700a4003000e0005e'): 21, _X('00df00a2002900e80046'): 0}

    def detailContent(self, ids):
        try:
            raw = self._post(_X('008400ac002d00e0000500b7003e00f100df00a2007200ff001f00e8002800ec00ca00a0003c00a6004d00a2003800da00ce00b9003c00e00046'), self._secure_body({_X('00c200a9'): str(ids[0])}))
            f = self._pb_parse(self._api_data(raw))
            cover_raw = self._first(f, 2, b'')
            cover = self._parse_cover(cover_raw) if cover_raw else {}
            sources = {}
            for item in f.get(29, []):
                video = self._parse_video(item)
                quality = video.get(_X('00d800a2002800fb004900a2001300fd00c5'), _X('')) or video.get(_X('00d800a2002800fb004900a2'), _X('')) or _X('67817728')
                source = video.get(_X('00d800a2002800fb004900a2'), _X('')) or _X('')
                line_name = f"{quality}{_X('008b00e5')}{source}{_X('0082')}" if source and quality != source else quality
                path = video[_X('00db00ac002900e1')]
                if not self.isVideoFormat(path):
                    token = base64.b64encode(json.dumps({_X('00dd00a2003900d9004600a6003500d800d900a20030'): video[_X('00d800a2002800fb004900a2')], _X('00db00a1003c00f0007f00b50020'): path}, ensure_ascii=False, separators=(_X('0087'), _X('0091'))).encode()).decode()
                else:
                    token = path
                sources.setdefault(line_name, []).append((video[_X('00df00a4002900e5004f')] or _X('640665f3')) + _X('008f') + token)
            lines = [{_X('00c500ac003000ec'): name, _X('00de00bf003100fa'): urls} for name, urls in sources.items()]
            lines = self._sort_and_filter_lines(lines)
            lines = self._rename_lines(lines)
            play_from = _X('008f00e90079').join([line[_X('00c500ac003000ec')] for line in lines])
            play_url = _X('008f00e90079').join([_X('0088').join(line[_X('00de00bf003100fa')]) for line in lines])
            vod = {_X('00dd00a2003900d6004300a3'): str(ids[0]), _X('00dd00a2003900d6004400a6002100fb'): self._text(self._first(f, 9)), _X('00dd00a2003900d6005a00ae002f'): cover.get(_X('00db00ac002900e1')) or cover.get(_X('00df00a5002800e40048'), _X('')), _X('00dd00a2003900d6004b00a4003800f100d9'): self._text(self._first(f, 25)), _X('00dd00a2003900d6004e00ae003e00fb00c800b9003200fb'): self._text(self._first(f, 12)), _X('00dd00a2003900d6004b00b5002900ff'): self._text(self._first(f, 1)), _X('00dd00a2003900d6005300a2002d00ec'): str(self._first(f, 18, _X(''))), _X('00dd00a2003900d6005800a2002100ff00d900a6002e'): self._text(self._first(f, 26)), _X('00dd00a2003900d6004900a8002200ea00ce00a30029'): self._text(self._first(f, 6)), _X('00dd00a2003900d6005a00ab002d00e700f400ab002f00e60047'): play_from, _X('00dd00a2003900d6005a00ab002d00e700f400b8002f00e5'): play_url}
            return {_X('00c700a4002e00fd'): [vod]}
        except:
            return {_X('00c700a4002e00fd'): []}

    def searchContent(self, key, quick, pg=_X('009a')):
        try:
            raw = self._post(_X('008400ac002d00e0000500b7003e00f100df00a2007200ff001f00e8002800ec00ca00a0003c00a6005900a2002d00ec00c800a5'), self._secure_body({_X('00d800a8003c00fb004900af000700fb00d200be'): key, _X('00db00ac003a00ec'): str(pg), _X('00db00ac003a00ec005900ae003600fb'): _X('009900fc')}))
            results = self._parse_drama_page(raw)
            if results:
                return {_X('00c700a4002e00fd'): [results[0]]}
            return {_X('00c700a4002e00fd'): []}
        except:
            return {_X('00c700a4002e00fd'): []}

    def playerContent(self, flag, id, vipFlags):
        try:
            if self.isVideoFormat(id):
                return {_X('00db00ac002f00fa004f'): 0, _X('00de00bf0031'): id, _X('00c300a8003c00ed004f00b5'): {}}
            params = json.loads(base64.b64decode(id).decode(_X('00de00b9003b00a40012')))
            raw = self._post(_X('008400ac002d00e0000500b7003e00f100df00a2007200ff001f00e8003a00f700cf00a8003200dc005900a6002e00f200ce0098002f00e5'), self._secure_body(params))
            f = self._pb_parse(self._api_data(raw))
            headers = {}
            for entry in f.get(6, []):
                ef = self._pb_parse(entry)
                k, v = (self._text(self._first(ef, 1)), self._text(self._first(ef, 2)))
                if k:
                    headers[k] = v
            return {_X('00db00ac002f00fa004f'): 0, _X('00de00bf0031'): self._text(self._first(f, 1)), _X('00c300a8003c00ed004f00b5'): headers}
        except:
            return {_X('00db00ac002f00fa004f'): 1, _X('00de00bf0031'): id, _X('00c300a8003c00ed004f00b5'): {}}

    def localProxy(self, param):
        return [404, _X('00df00a8002500fd000500b7002000ff00c200a3'), _X(''), None]

    def destroy(self):
        if self.session:
            try:
                self.session.close()
            except:
                pass
