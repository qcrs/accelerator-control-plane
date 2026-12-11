import struct
import unittest

from audit_passthrough import parse_iort


def table(node,mapping_count=1):
    header=bytearray(48)
    header[:4]=b'IORT'
    struct.pack_into('<I',header,4,len(header)+len(node))
    header[8]=1
    struct.pack_into('<III',header,36,mapping_count,48,0)
    data=header+node
    data[9]=(-sum(data))%256
    return data


class IORTTests(unittest.TestCase):
    def test_smmu_node_is_distinguished_from_a_plain_iort_table(self):
        node=struct.pack('<BHBIII',4,68,1,0,0,0)+struct.pack('<Q',0x20000000)+bytes(44)
        result=parse_iort(table(node))
        self.assertEqual(result['smmuNodeCount'],1)
        self.assertEqual(result['nodes'][0]['baseAddress'],'0x20000000')
        its=struct.pack('<BHBIII',0,20,0,0,0,0)+bytes(4)
        self.assertEqual(parse_iort(table(its))['smmuNodeCount'],0)

    def test_corrupt_and_truncated_firmware_data_is_rejected(self):
        node=struct.pack('<BHBIII',0,20,0,0,0,0)+bytes(4)
        valid=table(node)
        corrupt=bytearray(valid);corrupt[-1]=1
        with self.assertRaisesRegex(ValueError,'checksum'):parse_iort(corrupt)
        with self.assertRaisesRegex(ValueError,'node offset'):parse_iort(table(node,2))
        with self.assertRaisesRegex(ValueError,'header'):parse_iort(b'IORT')


if __name__=='__main__':unittest.main()
