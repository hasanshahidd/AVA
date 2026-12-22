const express = require('express');
const router = express.Router();
const https = require('https');

router.use(authenticate);

router.get('/:userId', (req, res) => res.json({}));
router.route('/:userId/limits')
  .get((req, res) => res.json({}))
  .put((req, res) => res.json({}));

const agent = new https.Agent({ rejectUnauthorized: false });
module.exports = router;
