"""离线验证税号查验补链，保持证书、主机名及失败分类边界。"""
import importlib.util
from pathlib import Path
import ssl
import unittest
from unittest.mock import patch
from cryptography import x509
from cryptography.hazmat.primitives import hashes

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('nif_lookup', ROOT/'models/nif_lookup.py')
lookup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lookup)


class NifTlsTests(unittest.TestCase):
    def test_public_intermediate_identity(self):
        """固定官方中间证书指纹及 CA 用途，防止误放叶证书或私钥。"""
        data=(ROOT/'certs/digicert_global_g2_tls_rsa_sha256_2020_ca1.pem').read_bytes()
        cert=x509.load_pem_x509_certificate(data)
        self.assertEqual(cert.fingerprint(hashes.SHA256()).hex(),
                         'c8025f9fc65fdfc95b3ca8cc7867b9a587b5277973957917463fc813d0b625a9')
        self.assertTrue(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
        self.assertNotIn(b'PRIVATE KEY',data)

    def test_direct_and_proxy_verify(self):
        """实际直连和代理连接池均加载补链上下文，不关闭校验或信任不完整链。"""
        adapter=lookup.SystemTrustAdapter()
        contexts=[adapter.poolmanager.connection_pool_kw['ssl_context'],
                  adapter.proxy_manager_for('http://127.0.0.1:9999').connection_pool_kw['ssl_context']]
        for context in contexts:
            self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertFalse(context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN)

    def test_invalid_tls_is_not_unknown_nif(self):
        """证书错误仍终止查询，不降级连接也不误判查无税号。"""
        with patch.object(lookup.requests.Session,'get',side_effect=lookup.requests.exceptions.SSLError('invalid cert')), \
             patch.object(lookup.requests.Session,'post') as post:
            result=lookup.query_nif('5000000001')
        self.assertEqual(result,{'state':'error','error_code':'tls_error','error_stage':'get_form'})
        post.assert_not_called()

    def test_missing_certificate_fails_closed(self):
        """证书文件缺失时不以不验证的上下文继续。"""
        with patch.object(lookup.truststore.SSLContext,'load_verify_locations',side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                lookup.SystemTrustAdapter()


if __name__=='__main__':
    unittest.main(verbosity=2)
