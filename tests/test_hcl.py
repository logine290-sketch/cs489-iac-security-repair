import pytest

from iacrepair.hcl import HclError, address_at_line, blocks, find_block, normalise_address, references, replace_block

SOURCE = '''# comment with a brace {
resource "aws_s3_bucket" "data" {
  bucket = "${local.prefix}-data-${var.env == "}" ? "a" : "b"}"
  tags   = { Name = "data" } // trailing }
}

resource "aws_instance" "web" {
  user_data = <<-EOF
    echo "}" > /tmp/x
    EOF
  subnet_id = aws_subnet.main.id
}
'''


def test_blocks_ignore_braces_in_strings_comments_and_heredocs():
    found = blocks(SOURCE)
    assert [b.address for b in found] == ["aws_s3_bucket.data", "aws_instance.web"]
    assert found[0].start_line == 2 and found[0].text.endswith("}")


def test_replace_changes_only_the_named_block():
    new = replace_block(SOURCE, "aws_s3_bucket.data", 'resource "aws_s3_bucket" "data" {\n}')
    assert find_block(new, "aws_s3_bucket.data").text == 'resource "aws_s3_bucket" "data" {\n}'
    assert find_block(new, "aws_instance.web").text == find_block(SOURCE, "aws_instance.web").text


def test_references_and_addresses():
    assert references(blocks(SOURCE)[1].text) == ["aws_subnet.main"]
    assert normalise_address("module.storage.aws_s3_bucket.b[0]") == "aws_s3_bucket.b"
    assert normalise_address("data.aws_ami.ubuntu") == "data.aws_ami.ubuntu"


def test_resource_is_found_by_line_number():
    assert address_at_line(SOURCE, 4) == "aws_s3_bucket.data"
    assert address_at_line(SOURCE, 9) == "aws_instance.web"
    assert address_at_line(SOURCE, 1) is None


@pytest.mark.parametrize("bad", ['resource "a" "b" {', "Here is the code:", 'resource "a" "b" { x = "y }'])
def test_invalid_text_is_rejected(bad):
    with pytest.raises(HclError):
        blocks(bad)
